package ledger_test

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"reflect"
	"slices"
	"testing"

	"memorystrata/internal/fixture"
	"memorystrata/internal/ledger"
)

func prefix(t *testing.T, n int) ledger.Snapshot {
	t.Helper()
	s := ledger.Empty(ledger.Private)
	for _, op := range fixture.Private()[:n] {
		next, _, err := s.Apply(op)
		if err != nil {
			t.Fatal(err)
		}
		s = next
	}
	return s
}

func query(t *testing.T, v ledger.View, day int) ledger.Answer {
	t.Helper()
	a, err := v.Query(fixture.Project, fixture.Channel, fixture.Day(day))
	if err != nil {
		t.Fatal(err)
	}
	return a
}

func view(t *testing.T, s ledger.Snapshot, cut int) ledger.View {
	t.Helper()
	v, err := s.At(cut)
	if err != nil {
		t.Fatal(err)
	}
	return v
}

func TestKnownAtAndCorrections(t *testing.T) {
	s := prefix(t, 11)
	for _, tc := range []struct {
		when    string
		version int
		want    string
	}{
		{"2031-03-01T09:59:59Z", 0, ""},
		{fixture.Instant(6), 1, "A"},
		{"2031-03-10T09:59:59.999999999Z", 2, "A"},
		{fixture.Instant(10), 3, "B"},
	} {
		v, err := s.KnownAt(tc.when)
		if err != nil {
			t.Fatal(err)
		}
		a := query(t, v, 6)
		if a.Version != tc.version || a.Value != tc.want {
			t.Errorf("%s: %+v", tc.when, a)
		}
	}
	v := view(t, s, 3)
	for _, tc := range []struct {
		day                int
		value, from, until string
	}{
		{4, "A", fixture.Day(1), fixture.Day(5)},
		{5, "B", fixture.Day(5), fixture.Day(8)},
		{7, "B", fixture.Day(5), fixture.Day(8)},
		{8, "C", fixture.Day(8), ""},
	} {
		a := query(t, v, tc.day)
		if a.Value != tc.value || a.From != tc.from || a.Until != tc.until {
			t.Errorf("boundary: %+v", a)
		}
	}
	if a := query(t, view(t, s, 4), 7); a.Status != ledger.Absent || a.Until != fixture.Day(8) {
		t.Errorf("real stop: %+v", a)
	}
	if a := query(t, view(t, s, 5), 7); a.Status != ledger.Ready || a.Value != "B" {
		t.Errorf("corrected stop: %+v", a)
	}
	if a := query(t, view(t, s, 6), 6); a.Status != ledger.Disputed || a.Value != "" || !slices.Equal(a.Sources, []string{"r-b", "r-z"}) {
		t.Errorf("dispute: %+v", a)
	}
	if a := query(t, view(t, s, 7), 6); a.Status != ledger.Ready || a.Value != "B" || !slices.Equal(a.Decisions, []string{"confirm-b"}) {
		t.Errorf("review: %+v", a)
	}
	if _, ok := v.Record(ledger.Link{ID: "end", Revision: 1}); ok {
		t.Error("future version exposed")
	}
	if _, ok := v.Source("r-stop"); ok {
		t.Error("future source exposed")
	}
	if _, ok := v.Decision("review-conflict"); ok {
		t.Error("future review exposed")
	}
	if _, err := s.KnownAt("unknown"); !errors.Is(err, ledger.ErrCutoff) {
		t.Error("bad cutoff accepted")
	}
	if _, err := s.At(12); !errors.Is(err, ledger.ErrCutoff) {
		t.Error("future version accepted")
	}
	if _, err := v.Query(fixture.Project, fixture.Channel, "2031-02-31"); !errors.Is(err, ledger.ErrInvalid) {
		t.Error("bad calendar date accepted")
	}
}

func TestGapIsNotClearedByLaterDelivery(t *testing.T) {
	s := prefix(t, 11)
	before := view(t, s, 8)
	if a := query(t, before, 15); a.Status != ledger.Pending || len(a.Sources) > 0 || a.Value != "" {
		t.Fatalf("gap leaked old state: %+v", a)
	}
	doc, err := before.Query(fixture.Docs, fixture.Format, fixture.Day(15))
	if err != nil || doc.Status != ledger.Ready || doc.Value != "markdown" {
		t.Fatalf("unrelated read: %+v, %v", doc, err)
	}
	unknown, err := before.Query("new", "unclassified", fixture.Day(15))
	if err != nil || unknown.Status != ledger.Pending {
		t.Fatalf("unknown relevance: %+v, %v", unknown, err)
	}
	after := view(t, s, 9)
	if a := query(t, after, 17); a.Value != "C" || a.Until != fixture.Day(18) {
		t.Errorf("scheduled boundary: %+v", a)
	}
	if a := query(t, after, 18); a.Value != "D" || a.Progress.Head != 103 {
		t.Errorf("future transition: %+v", a)
	}
	if a := query(t, view(t, s, 10), 19); a.Status != ledger.Pending || a.Progress.Head != 104 || a.Progress.Scanned != 103 {
		t.Errorf("unscanned tail: %+v", a)
	}
	if a := query(t, view(t, s, 11), 19); a.Value != "D" {
		t.Errorf("post-scan: %+v", a)
	}
	if a := query(t, before, 15); a.Status != ledger.Pending {
		t.Error("old snapshot was mutated")
	}
	r := fixture.Private()[8]
	preserved, ack, err := s.Apply(r)
	if err != nil || ack.Version != 9 || preserved.Version() != 11 {
		t.Fatalf("repair replay: %+v / %v", ack, err)
	}
}

func TestIdentityAndVersionScan(t *testing.T) {
	s := prefix(t, 8)
	v := view(t, s, 8)
	a, ok := v.Source("r-b")
	b, ok2 := v.Source("r-b-again")
	if !ok || !ok2 || a.ID == b.ID || a.Sequence == b.Sequence || !bytes.Equal(a.Bytes, b.Bytes) {
		t.Fatal("distinct arrivals collapsed")
	}
	guess, ok := v.Record(ledger.Link{ID: "guess", Revision: 1})
	if !ok || guess.Status != ledger.Candidate || guess.Confidence != nil || guess.Evidence[0].Group != "event-r-b" {
		t.Fatal("candidate lost identity or unknown score")
	}
	late, ok := v.Record(ledger.Link{ID: "b", Revision: 1})
	const testOnlyGate = 0.8
	if !ok || late.Confidence == nil || *late.Confidence >= testOnlyGate || late.DecisionID != "confirm-b" {
		t.Fatal("review silently changed score")
	}
	if a := query(t, view(t, s, 7), 6); a.Value == "UNCONFIRMED" || len(a.Records) != 1 {
		t.Error("candidate escaped into normal results")
	}
	doc, ok := v.Record(ledger.Link{ID: "format", Revision: 1})
	if !ok || doc.Scope == late.Scope || !reflect.DeepEqual(doc.Links, []ledger.Link{{ID: "b", Revision: 1}}) {
		t.Fatal("cross-scope link lost")
	}
	scan, err := s.Scan(4, 7)
	if err != nil || len(scan) != 3 || scan[0].Version != 5 || !slices.Contains(scan[0].Affected, "record:end@2") || !slices.Contains(scan[2].Affected, "decision:review-conflict") {
		t.Fatalf("scan: %+v %v", scan, err)
	}
	for _, pair := range [][2]int{{-1, 0}, {4, 3}, {0, 9}} {
		if _, err := s.Scan(pair[0], pair[1]); !errors.Is(err, ledger.ErrCutoff) {
			t.Error("invalid scan cursor treated as empty")
		}
	}
}

func TestBadInputsFailClosed(t *testing.T) {
	tests := []struct {
		name   string
		index  int
		mutate func(*ledger.Mutation)
	}{
		{"invalid-utf8-body", 0, func(m *ledger.Mutation) { m.Records[0].Body = string([]byte{0xff}) }},
		{"gap-closed-without-record", 8, func(m *ledger.Mutation) { m.Records = nil }},
		{"missing-attachment", 0, func(m *ledger.Mutation) { m.Sources[0].Bytes = nil }},
		{"checksum", 0, func(m *ledger.Mutation) { m.Sources[0].Bytes[0] ^= 1 }},
		{"missing-evidence", 0, func(m *ledger.Mutation) { m.Records[0].Evidence[0].SourceID = "missing" }},
		{"partition", 0, func(m *ledger.Mutation) { m.Records[0].Level = ledger.Sensitive }},
		{"future-source", 0, func(m *ledger.Mutation) { m.Sources[0].Received = fixture.Instant(2) }},
		{"invalid-path", 0, func(m *ledger.Mutation) { m.Records[0].ID = "../escape" }},
		{"timezone", 0, func(m *ledger.Mutation) { m.Records[0].Zone = "Local" }},
		{"wrong-day", 0, func(m *ledger.Mutation) { m.Records[0].ValidFrom = "unknown" }},
		{"auto-unknown", 0, func(m *ledger.Mutation) { m.Records[0].Confidence = nil }},
		{"auto-no-support", 0, func(m *ledger.Mutation) { m.Records[0].Evidence[0].Direction = "against" }},
		{"unscanned", 0, func(m *ledger.Mutation) { m.ScanTo = 0 }},
		{"missing-decision", 2, func(m *ledger.Mutation) { m.Decisions = nil }},
		{"wrong-decision", 2, func(m *ledger.Mutation) { m.Decisions[0].Target.ID = "a" }},
		{"wrong-review", 2, func(m *ledger.Mutation) { m.Decisions[0].Reviewed = []string{"r-a"} }},
		{"duplicate-source", 2, func(m *ledger.Mutation) { m.Sources[0].ID = "r-a" }},
		{"sequence-hole", 2, func(m *ledger.Mutation) { m.Sources[0].Sequence = 4 }},
		{"invalid-extension", 2, func(m *ledger.Mutation) { m.Records[0].Extra["x"] = json.RawMessage(`{"k":1,"k":2}`) }},
		{"revision-gap", 4, func(m *ledger.Mutation) { m.Records[0].Revision = 4 }},
		{"changed-creation", 4, func(m *ledger.Mutation) { m.Records[0].Created = m.At }},
		{"dangling-link", 7, func(m *ledger.Mutation) { m.Records[0].Links[0].Revision = 99 }},
		{"link-to-gap", 7, func(m *ledger.Mutation) { m.Records[0].Evidence[0].SourceID = "r-102" }},
		{"wrong-resolution", 8, func(m *ledger.Mutation) { m.Resolve = []int{101} }},
		{"frontier-regression", 8, func(m *ledger.Mutation) { m.ScanTo = 90 }},
		{"frontier-overrun", 8, func(m *ledger.Mutation) { m.ScanTo = 500 }},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			s := prefix(t, tc.index)
			m := fixture.Private()[tc.index]
			tc.mutate(&m)
			next, _, err := s.Apply(m)
			if !errors.Is(err, ledger.ErrInvalid) || next.Version() != s.Version() {
				t.Fatalf("v%d err=%v", next.Version(), err)
			}
		})
	}
}

func TestRetractingReviewedClaimRequiresNewDecision(t *testing.T) {
	s := prefix(t, 3)
	m := fixture.Private()[3]
	r := fixture.Private()[2].Records[0]
	r.Revision = 2
	r.Status = ledger.Retracted
	r.DecisionID = ""
	r.Updated = m.At
	m.Records = []ledger.Record{r}
	if _, _, err := s.Apply(m); !errors.Is(err, ledger.ErrInvalid) {
		t.Fatal("automatic override of human decision")
	}
}

func TestWireIntegrity(t *testing.T) {
	s := prefix(t, 3)
	b, err := ledger.Export(s)
	if err != nil {
		t.Fatal(err)
	}
	for _, bad := range [][]byte{
		b[:len(b)-1], append(slices.Clone(b), []byte("{}")...),
		bytes.Replace(b, []byte("confirm-b"), []byte("confirm-x"), 1),
		bytes.Replace(b, []byte(`"snapshot":`), []byte(`"snapshot":null,"snapshot":`), 1),
		bytes.Replace(b, []byte(`"snapshot":`), []byte(`"unknown":1,"snapshot":`), 1),
		bytes.Replace(b, []byte("confirm-b"), []byte{0xff}, 1),
		bytes.Replace(b, []byte(`"snapshot":`), []byte(`"SNAPSHOT":null,"snapshot":`), 1),
	} {
		if _, err := ledger.Import(bad); err == nil {
			t.Fatal("accepted invalid wire data")
		}
	}
	for i, mutate := range []func(*ledger.Snapshot){
		func(x *ledger.Snapshot) { x.Format = "future/v2" },
		func(x *ledger.Snapshot) { x.History[2].Receipt = ledger.Receipt{} },
		func(x *ledger.Snapshot) { x.History[1].Receipt.Previous = "bad" },
		func(x *ledger.Snapshot) { x.History[0].Request.Records[0].Body += "x" },
		func(x *ledger.Snapshot) { x.History[2].Request.Records[0].Extra["future"] = json.RawMessage("null") },
	} {
		copy, err := ledger.Import(b)
		if err != nil {
			t.Fatal(err)
		}
		mutate(&copy)
		if err = copy.Validate(); !errors.Is(err, ledger.ErrInvalid) {
			t.Errorf("tamper %d: %v", i, err)
		}
	}
}

// Permutations use the same physical evidence, policies and effective days;
// publication order, sequence numbers and wall times deliberately change.
func TestPermutationsAndRedelivery(t *testing.T) {
	total, points := 0, 0
	for _, scenario := range [][]int{{0, 1, 2}, {0, 1, 2, 3}, {0, 1}} {
		var visit func([]int, []int)
		visit = func(order, rest []int) {
			if len(rest) > 0 {
				for i, n := range rest {
					left := slices.Delete(slices.Clone(rest), i, i+1)
					visit(append(order, n), left)
				}
				return
			}
			total++
			s := ledger.Empty(ledger.Private)
			fixtures := fixture.Private()
			var sent []ledger.Mutation
			for i, index := range order {
				m := fixtures[index]
				m.ID = fmt.Sprintf("reordered-%d", index)
				m.At = fixture.Instant(15 + i)
				m.Base = i
				m.ScanTo = i + 1
				m.Sources[0].Sequence = i + 1
				m.Records[0].Created, m.Records[0].Updated = m.At, m.At
				if len(m.Decisions) > 0 {
					m.Decisions[0].At = m.At
				}
				sent = append(sent, m)
			}
			for round := 0; round < 2; round++ {
				for i, m := range sent {
					next, ack, err := s.Apply(m)
					if err != nil || ack.Version != i+1 {
						t.Fatalf("%v: %v, ack=%+v", order, err, ack)
					}
					s = next
				}
			}
			if s.Version() != len(order) {
				t.Fatal("duplicate delivery")
			}
			v := view(t, s, len(order))
			for day := 1; day <= 12; day++ {
				want := "A"
				switch {
				case day >= 8:
					want = "C"
				case len(order) == 4 && day == 7:
					want = ""
				case len(order) >= 3 && day >= 5:
					want = "B"
				}
				got := query(t, v, day)
				if got.Value != want || (want == "" && got.Status != ledger.Absent) || (want != "" && got.Status != ledger.Ready) {
					t.Fatalf("order %v day %d: %+v; want %q", order, day, got, want)
				}
				points++
			}
		}
		visit(nil, scenario)
	}
	if total != 32 || points != 384 {
		t.Fatal(total, points)
	}
	t.Logf("%d orders, %d day-level checks; each operation delivered twice", total, points)
}

func TestPinnedViewCannotBeChangedViaAuditDTOs(t *testing.T) {
	s := prefix(t, 8)
	v := view(t, s, 8)
	ref := ledger.Link{ID: "b", Revision: 1}
	r, _ := v.Record(ref)
	raw, _ := v.Source("r-102")
	review, _ := v.Decision("confirm-b")
	r.Evidence[0].SourceID = "changed"
	*r.Confidence = 0
	r.Extra["future"][0] = '!'
	raw.Bytes[0] ^= 1
	raw.Gap.ExcludedAnchors[0] = fixture.Channel
	review.Reviewed[0] = "changed"
	s.History[2].Request.Records[0].Evidence[0].SourceID = "tampered"
	fresh, _ := v.Record(ref)
	attachment, _ := v.Source("r-102")
	d, _ := v.Decision("confirm-b")
	if fresh.Evidence[0].SourceID != "r-b" || *fresh.Confidence == 0 || !json.Valid(fresh.Extra["future"]) || ledger.SHA(attachment.Bytes) != attachment.SHA256 || d.Reviewed[0] != "r-b" {
		t.Fatal("frozen view was modified")
	}
	if a := query(t, v, 15); a.Status != ledger.Pending {
		t.Fatal("gap bypassed by mutating a returned source")
	}
}
