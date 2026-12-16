package ledger

import (
	"encoding/json"
	"fmt"
	"maps"
	"reflect"
	"regexp"
	"slices"
	"strings"
	"time"
	_ "time/tzdata"
	"unicode/utf8"
)

var idPattern = regexp.MustCompile(`^[a-z0-9][a-z0-9._-]{0,63}$`)

func ids(xs ...string) bool {
	for _, x := range xs {
		if !idPattern.MatchString(x) {
			return false
		}
	}
	return true
}

func instant(s string) (time.Time, bool) {
	t, err := time.Parse(time.RFC3339Nano, s)
	return t, err == nil && strings.HasSuffix(s, "Z")
}

func day(s string) bool {
	_, err := time.Parse(time.DateOnly, s)
	return err == nil
}

// A projection is reconstructed from one fixed prefix of publication history.
// It is disposable. Only the recorded inputs, decisions and receipts migrate.
type projection struct {
	level     string
	version   int
	parent    string
	last      time.Time
	sources   map[string]Source
	latest    map[string]Record
	versions  map[Link]Record
	decisions map[string]Decision
	receipts  map[string]Receipt
	zones     map[string]string
	scanned   int
	gaps      map[int]Gap
}

func project(s Snapshot, cut int) (*projection, error) {
	if s.Format != Format || (s.Level != Private && s.Level != Sensitive) {
		return nil, invalid("format or level")
	}
	if cut < 0 || cut > s.Version() {
		return nil, ErrCutoff
	}
	p := &projection{
		level: s.Level, sources: map[string]Source{}, latest: map[string]Record{},
		versions: map[Link]Record{}, decisions: map[string]Decision{},
		receipts: map[string]Receipt{}, zones: map[string]string{}, gaps: map[int]Gap{},
	}
	for _, c := range s.History[:cut] {
		if _, ok := p.receipts[c.Request.ID]; ok {
			return nil, invalid("duplicate published operation")
		}
		ack, err := p.append(c.Request)
		if err != nil {
			return nil, fmt.Errorf("%w: version %d: %v", ErrInvalid, p.version+1, err)
		}
		if !reflect.DeepEqual(ack, c.Receipt) {
			return nil, invalid("missing or changed receipt")
		}
	}
	return p, nil
}

func (s Snapshot) Validate() error {
	_, err := project(s, s.Version())
	return err
}

// Apply validates the snapshot before any retry. A receipt is looked up before
// testing Base: a retry may legitimately be several published versions late.
func (s Snapshot) Apply(m Mutation) (Snapshot, Receipt, error) {
	p, err := project(s, s.Version())
	if err != nil {
		return s, Receipt{}, err
	}
	// encoding/json replaces malformed UTF-8. Do not silently repair a
	// Markdown body: it is part of the evidence-preserving round trip.
	for _, record := range m.Records {
		if !utf8.ValidString(record.Body) {
			return s, Receipt{}, invalid("body encoding")
		}
	}
	b, err := json.Marshal(m)
	if err != nil {
		return s, Receipt{}, invalid("operation JSON")
	}
	// Detach caller-owned buffers. Ambiguous JSON cannot become a receipt.
	var frozen Mutation
	if err = Strict(b, &frozen); err != nil {
		return s, Receipt{}, err
	}
	if prior, ok := p.receipts[m.ID]; ok {
		if SHA(b) != prior.Payload {
			return s, Receipt{}, ErrReuse
		}
		return s, prior, nil
	}
	ack, err := p.append(frozen)
	if err != nil {
		return s, Receipt{}, err
	}
	s.History = append(slices.Clip(s.History), Commit{frozen, ack})
	ack.Affected = slices.Clone(ack.Affected)
	return s, ack, nil
}

func (p *projection) append(m Mutation) (Receipt, error) {
	if m.Base != p.version {
		return Receipt{}, ErrStale
	}
	t, ok := instant(m.At)
	if !ids(m.ID, m.Policy) || m.Level != p.level || !ok || t.Before(p.last) {
		return Receipt{}, invalid("identity, publication time or partition")
	}
	affected := map[string]struct{}{}
	mark := func(key string) { affected[key] = struct{}{} }
	for _, src := range m.Sources {
		if err := p.addSource(src, t); err != nil {
			return Receipt{}, err
		}
		mark("source:" + src.ID)
	}
	if m.ScanTo != 0 {
		if m.ScanTo < p.scanned || m.ScanTo > len(p.sources) {
			return Receipt{}, invalid("scan frontier")
		}
		if m.ScanTo > p.scanned {
			mark("scan")
			p.scanned = m.ScanTo
		}
	}
	for _, n := range m.Resolve {
		if _, ok := p.gaps[n]; !ok || n > p.scanned {
			return Receipt{}, invalid("resolution without scanned gap")
		}
		delete(p.gaps, n)
		mark(fmt.Sprintf("gap:%d", n))
	}
	for _, dec := range m.Decisions {
		if err := p.addDecision(dec, t); err != nil {
			return Receipt{}, err
		}
		mark("decision:" + dec.ID)
	}
	seen := map[string]bool{}
	for _, r := range m.Records {
		if seen[r.ID] {
			return Receipt{}, invalid("two revisions of an ID in one publication")
		}
		if err := p.addRecord(r, m.At); err != nil {
			return Receipt{}, err
		}
		seen[r.ID] = true
		mark(fmt.Sprintf("record:%s@%d", r.ID, r.Revision))
	}
	// In this drill the only supported gap closure is a successful
	// reprocessing with a versioned assessment tied to the original receipt.
	for _, n := range m.Resolve {
		covered := false
		for _, r := range m.Records {
			for _, e := range r.Evidence {
				if p.sources[e.SourceID].Sequence == n {
					covered = true
				}
			}
		}
		if !covered {
			return Receipt{}, invalid("gap closed without assessment")
		}
	}
	// Cross-scope links within a publication need not be in topological order.
	for _, r := range m.Records {
		for _, ref := range r.Links {
			if _, ok := p.versions[ref]; !ok {
				return Receipt{}, invalid("missing pinned record")
			}
		}
	}
	for _, d := range m.Decisions {
		if !seen[d.Target.ID] || p.versions[d.Target].DecisionID != d.ID {
			return Receipt{}, invalid("orphan decision")
		}
	}
	if len(affected) == 0 {
		return Receipt{}, invalid("empty operation")
	}
	raw, err := json.Marshal(m)
	if err != nil {
		return Receipt{}, invalid("unencodable request")
	}
	ack := Receipt{m.ID, p.version + 1, p.parent, SHA(raw), slices.Sorted(maps.Keys(affected))}
	data, err := json.Marshal(ack)
	if err != nil {
		return Receipt{}, err
	}
	p.parent, p.version, p.last = SHA(data), ack.Version, t
	p.receipts[m.ID] = ack
	return ack, nil
}

func (p *projection) addSource(s Source, at time.Time) error {
	if !ids(s.ID, s.Origin, s.Edition) || s.Sequence != len(p.sources)+1 || len(s.Bytes) == 0 || SHA(s.Bytes) != s.SHA256 {
		return invalid("source identity, sequence or bytes")
	}
	if _, ok := p.sources[s.ID]; ok {
		return invalid("duplicate receipt ID")
	}
	received, ok := instant(s.Received)
	if !ok || received.After(at) {
		return invalid("receipt time")
	}
	if issued, ok := instant(s.Issued); s.Issued != "unknown" && (!ok || issued.After(received)) {
		return invalid("issue time")
	}
	s = cloneSource(s)
	if g := s.Gap; g != nil {
		if g.Reason == "" || g.RetryWhen == "" || !ids(g.ExcludedAnchors...) {
			return invalid("gap metadata")
		}
		p.gaps[s.Sequence] = *g
	}
	p.sources[s.ID] = s
	return nil
}

func (p *projection) usable(id string) bool {
	s, ok := p.sources[id]
	_, missing := p.gaps[s.Sequence]
	return ok && !missing && s.Sequence <= p.scanned
}

func (p *projection) addDecision(d Decision, at time.Time) error {
	reviewed, ok := instant(d.At)
	if !ids(d.ID, d.Reviewer) || d.Reason == "" || len(d.Reviewed) == 0 || !ok || reviewed.After(at) {
		return invalid("decision metadata")
	}
	if _, exists := p.decisions[d.ID]; exists {
		return invalid("duplicate decision")
	}
	for _, id := range d.Reviewed {
		if !p.usable(id) {
			return invalid("unavailable reviewed source")
		}
		received, _ := instant(p.sources[id].Received)
		if reviewed.Before(received) {
			return invalid("decision predates source")
		}
	}
	d.Reviewed = slices.Clone(d.Reviewed)
	p.decisions[d.ID] = d
	return nil
}

func (p *projection) addRecord(r Record, at string) error {
	if !ids(r.ID, r.Scope, r.Anchor, r.Author) || r.Level != p.level || len(r.Evidence) == 0 || r.Body == "" || !utf8.ValidString(r.Body) || r.Updated != at {
		return invalid("record metadata")
	}
	if !day(r.ValidFrom) && !(r.ValidFrom == "unknown" && r.Status == Candidate) {
		return invalid("invalid or missing effective day")
	}
	if _, err := time.LoadLocation(r.Zone); r.Zone == "" || r.Zone == "Local" || err != nil {
		return invalid("timezone")
	}
	if zone, ok := p.zones[r.Anchor]; ok && zone != r.Zone {
		return invalid("mixed anchor timezones")
	}
	p.zones[r.Anchor] = r.Zone
	if r.Kind != State && r.Kind != Stop || r.Kind == Stop && r.Value != "" || r.Kind == State && r.Value == "" {
		return invalid("transition type")
	}
	if !slices.Contains([]string{Accepted, Candidate, Disputed, Retracted}, r.Status) {
		return invalid("assessment status")
	}
	if r.Confidence != nil && (*r.Confidence < 0 || *r.Confidence > 1) {
		return invalid("confidence")
	}
	older, exists := p.latest[r.ID]
	if !exists {
		if r.Revision != 1 || r.Created != at || r.Status == Retracted {
			return invalid("first revision")
		}
	} else if r.Revision != older.Revision+1 || r.Created != older.Created || r.Anchor != older.Anchor || r.Scope != older.Scope || r.Kind != older.Kind {
		return invalid("revision lineage")
	} else if older.DecisionID != "" && r.DecisionID == "" {
		return invalid("automatic replacement of human review")
	}
	if r.DecisionID != "" {
		d, ok := p.decisions[r.DecisionID]
		if !ok || d.Target != (Link{r.ID, r.Revision}) {
			return invalid("wrong decision target")
		}
	}
	positive := false
	for _, e := range r.Evidence {
		if !p.usable(e.SourceID) || !ids(e.Group, e.Grade) || e.Fragment == "" || (e.Direction != "for" && e.Direction != "against") {
			return invalid("evidence reference")
		}
		positive = positive || e.Direction == "for"
		if r.DecisionID != "" && !slices.Contains(p.decisions[r.DecisionID].Reviewed, e.SourceID) {
			return invalid("evidence not reviewed")
		}
	}
	if r.Status == Accepted && r.DecisionID == "" && (!positive || r.Confidence == nil) {
		return invalid("unsupported automatic acceptance")
	}
	for key, x := range r.Extra {
		var value any
		if key == "" || Strict(x, &value) != nil {
			return invalid("invalid extension")
		}
	}
	r = cloneRecord(r)
	p.versions[Link{r.ID, r.Revision}] = r
	p.latest[r.ID] = r
	return nil
}
