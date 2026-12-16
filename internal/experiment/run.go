// Package experiment runs a repeatable, offline migration drill.
package experiment

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"path/filepath"
	"reflect"

	"memorystrata/internal/fixture"
	"memorystrata/internal/ledger"
	"memorystrata/internal/storage"
)

// Run needs an empty, private scratch directory. All targets are create-only.
func Run(dir string, w io.Writer) error {
	private := fixture.Private()
	wire, err := roundTrip(dir, private[:fixture.GapVersion], w)
	if err != nil {
		return fmt.Errorf("private: %w", err)
	}
	if _, err = roundTrip(dir, fixture.Sensitive(), w); err != nil {
		return fmt.Errorf("sensitive: %w", err)
	}
	// Recovery uses a disposable fourth copy. The three byte-comparison
	// checkpoints stay untouched. No live write-authority switch is simulated.
	recovery, err := storage.RestoreSQLite(filepath.Join(dir, "recovery.sqlite"), wire)
	if err != nil {
		return err
	}
	for _, m := range private[fixture.GapVersion:] {
		if _, err = storage.Commit(recovery, m); err != nil {
			return err
		}
	}
	recovered, err := storage.Snapshot(recovery)
	if err != nil {
		return err
	}
	checks := []expectation{
		{9, 17, ledger.Ready, "C"}, {9, 18, ledger.Ready, "D"},
		{10, 19, ledger.Pending, ""}, {11, 19, ledger.Ready, "D"},
	}
	if err = expect(recovered, checks); err != nil {
		return err
	}
	view, err := recovered.At(9)
	if err != nil {
		return err
	}
	progress := view.Progress()
	if progress.Head != 103 || progress.Scanned != 103 || len(progress.Gaps) != 0 {
		return errors.New("gap recovery did not preserve frontier")
	}
	fmt.Fprintln(w, "PASS recovery: 102 resolved without advancing H=103; day 17=C, day 18=D; unscanned 104=pending, scanned=ready")
	return nil
}

func roundTrip(dir string, ops []ledger.Mutation, w io.Writer) ([]byte, error) {
	level := ops[0].Level
	src, err := storage.NewGit(filepath.Join(dir, level+"-source.git"), ledger.Empty(level))
	if err != nil {
		return nil, err
	}
	for _, m := range ops {
		// Deliberately retain none of the returned receipts on the caller side.
		if _, err = storage.Commit(src, m); err != nil {
			return nil, fmt.Errorf("commit %s: %w", m.ID, err)
		}
	}
	wire, err := storage.Export(src)
	if err != nil {
		return nil, err
	}
	if level == ledger.Private && (bytes.Contains(wire, []byte("SENSITIVE-CANARY")) || bytes.Contains(wire, []byte(ledger.SHA(fixture.Sensitive()[0].Sources[0].Bytes)))) {
		return nil, errors.New("cross-partition canary")
	}
	db, err := storage.RestoreSQLite(filepath.Join(dir, level+".sqlite"), wire)
	if err != nil {
		return nil, err
	}
	middle, err := storage.Export(db)
	if err != nil {
		return nil, err
	}
	back, err := storage.RestoreGit(filepath.Join(dir, level+"-return.git"), middle)
	if err != nil {
		return nil, err
	}
	original, err := ledger.Import(wire)
	if err != nil {
		return nil, err
	}
	for i, b := range []storage.Store{src, db, back} {
		s, err := storage.Snapshot(b)
		if err != nil {
			return nil, err
		}
		if s.Version() != len(ops) || s.Level != level {
			return nil, errors.New("partition or version changed")
		}
		if level == ledger.Private {
			if err = verifyPrivate(s); err != nil {
				return nil, fmt.Errorf("checkpoint %d: %w", i, err)
			}
			if err = replay(b, ops[2], original.History[2].Receipt); err != nil {
				return nil, err
			}
		} else {
			v, e := s.At(1)
			if e != nil {
				return nil, e
			}
			a, e := v.Query("studio", "studio.signal", fixture.Day(2))
			if e != nil || a.Value != "SENSITIVE-CANARY" || a.Status != ledger.Ready {
				return nil, errors.New("restricted fixture missing")
			}
		}
		out, err := storage.Export(b)
		if err != nil {
			return nil, err
		}
		if !bytes.Equal(wire, out) {
			return nil, fmt.Errorf("checkpoint %d: portable bytes changed", i)
		}
	}
	fmt.Fprintf(w, "PASS %s: Markdown/Git -> SQLite -> fresh Git | versions=%d | sha256=%s\n", level, len(ops), ledger.SHA(wire))
	if level == ledger.Private {
		fmt.Fprintln(w, "PASS day 6: known then=A, later=B; day 7: stop=absent, correction=B; conflict=disputed, reviewed=B")
		fmt.Fprintln(w, "PASS retry o-3: original receipt v3 at v8; changed payload and stale new operation rejected")
		fmt.Fprintln(w, "PASS H=S=103, Q={102}: related=pending; proven unrelated=markdown")
		// Keep the facts but remove exactly one operation receipt. A new outer
		// checksum must not be sufficient to export an incomplete ledger.
		original.History[2].Receipt = ledger.Receipt{}
		if _, err = ledger.Export(original); !errors.Is(err, ledger.ErrInvalid) {
			return nil, errors.New("accepted a lost receipt")
		}
		fmt.Fprintln(w, "PASS negative control: same facts without receipt rejected")
	}
	return wire, nil
}

func replay(b storage.Store, op ledger.Mutation, want ledger.Receipt) error {
	got, err := storage.Commit(b, op)
	if err != nil {
		return err
	}
	if !reflect.DeepEqual(got, want) || got.Version != 3 {
		return errors.New("replayed receipt changed")
	}
	swapped := op
	swapped.Policy = "replacement"
	if _, err = storage.Commit(b, swapped); !errors.Is(err, ledger.ErrReuse) {
		return fmt.Errorf("operation ID collision accepted: %v", err)
	}
	stale := op
	stale.ID = "new-with-base-2"
	if _, err = storage.Commit(b, stale); !errors.Is(err, ledger.ErrStale) {
		return fmt.Errorf("stale operation accepted: %v", err)
	}
	return nil
}

type expectation struct {
	version, day  int
	status, value string
}

func expect(s ledger.Snapshot, checks []expectation) error {
	for _, c := range checks {
		v, err := s.At(c.version)
		if err != nil {
			return err
		}
		result, err := v.Query(fixture.Project, fixture.Channel, fixture.Day(c.day))
		if err != nil {
			return err
		}
		if result.Status != c.status || result.Value != c.value {
			return fmt.Errorf("v%d day %d: got %s/%q; want %s/%q", c.version, c.day, result.Status, result.Value, c.status, c.value)
		}
	}
	return nil
}

func verifyPrivate(s ledger.Snapshot) error {
	checks := []expectation{
		{0, 6, ledger.Absent, ""}, {1, 6, ledger.Ready, "A"}, {2, 6, ledger.Ready, "A"},
		{3, 4, ledger.Ready, "A"}, {3, 5, ledger.Ready, "B"}, {3, 6, ledger.Ready, "B"}, {3, 8, ledger.Ready, "C"},
		{4, 7, ledger.Absent, ""}, {5, 7, ledger.Ready, "B"},
		{6, 6, ledger.Disputed, ""}, {6, 8, ledger.Ready, "C"}, {7, 6, ledger.Ready, "B"},
		{8, 15, ledger.Pending, ""},
	}
	if err := expect(s, checks); err != nil {
		return err
	}
	v, err := s.KnownAt(fixture.Instant(6))
	if err != nil {
		return err
	}
	known, err := v.Query(fixture.Project, fixture.Channel, fixture.Day(6))
	if err != nil || known.Value != "A" || known.Version != 1 {
		return errors.New("recorded-time cutoff")
	}
	v, err = s.At(8)
	if err != nil {
		return err
	}
	if !reflect.DeepEqual(v.Progress(), ledger.Progress{Head: 103, Scanned: 103, Gaps: []int{102}}) {
		return errors.New("lost scan gap")
	}
	doc, err := v.Query(fixture.Docs, fixture.Format, fixture.Day(15))
	if err != nil || doc.Value != "markdown" || doc.Status != ledger.Ready {
		return errors.New("unrelated query blocked")
	}
	r, found := v.Record(ledger.Link{ID: "b", Revision: 1})
	expected := fixture.Private()[2].Records[0]
	if !found || r.Body != expected.Body || !bytes.Equal(r.Extra["future"], expected.Extra["future"]) || r.Confidence == nil || *r.Confidence != *expected.Confidence {
		return errors.New("body, opaque field or low score changed")
	}
	if d, ok := v.Decision(r.DecisionID); !ok || d.Target.ID != r.ID {
		return errors.New("human review lost")
	}
	return nil
}
