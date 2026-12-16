package ledger

import (
	"cmp"
	"maps"
	"slices"
)

const (
	Ready   = "ready"
	Absent  = "absent"
	Pending = "pending"
)

// View is trusted audit code over an already permitted partition. It is NOT an
// authorization check. A caller must not expose this view to an untrusted agent.
type View struct{ p *projection }

func (s Snapshot) At(version int) (View, error) {
	p, err := project(s, version)
	return View{p}, err
}

// KnownAt translates a UTC instant to the last complete publication by then.
// At(version) also distinguishes transactions recorded at the same instant.
func (s Snapshot) KnownAt(at string) (View, error) {
	t, ok := instant(at)
	if !ok {
		return View{}, ErrCutoff
	}
	ver := 0
	for _, c := range s.History {
		published, ok := instant(c.Request.At)
		if !ok {
			return View{}, ErrCutoff
		}
		if published.After(t) {
			break
		}
		ver++
	}
	return s.At(ver)
}

func (s Snapshot) Scan(after, through int) ([]Receipt, error) {
	if after < 0 || through < after || through > s.Version() {
		return nil, ErrCutoff
	}
	if err := s.Validate(); err != nil {
		return nil, err
	}
	var out []Receipt
	for _, c := range s.History[after:through] {
		r := c.Receipt
		r.Affected = slices.Clone(r.Affected)
		out = append(out, r)
	}
	return out, nil
}

// The audit DTOs are editable. Do not let a caller mutate a pinned view
// through a returned slice, map or pointer.
func cloneSource(x Source) Source {
	x.Bytes = slices.Clone(x.Bytes)
	if x.Gap != nil {
		g := *x.Gap
		g.ExcludedAnchors = slices.Clone(g.ExcludedAnchors)
		x.Gap = &g
	}
	return x
}

func cloneRecord(x Record) Record {
	x.Evidence = slices.Clone(x.Evidence)
	x.Links = slices.Clone(x.Links)
	if x.Confidence != nil {
		n := *x.Confidence
		x.Confidence = &n
	}
	x.Extra = maps.Clone(x.Extra)
	for k, v := range x.Extra {
		x.Extra[k] = slices.Clone(v)
	}
	return x
}

func (v View) Source(id string) (Source, bool) { x, ok := v.p.sources[id]; return cloneSource(x), ok }
func (v View) Record(ref Link) (Record, bool)  { x, ok := v.p.versions[ref]; return cloneRecord(x), ok }
func (v View) Decision(id string) (Decision, bool) {
	x, ok := v.p.decisions[id]
	x.Reviewed = slices.Clone(x.Reviewed)
	return x, ok
}

type Progress struct {
	Head    int   `json:"head"`
	Scanned int   `json:"scanned"`
	Gaps    []int `json:"gaps,omitempty"`
}

func (v View) Progress() Progress {
	var gaps []int
	for n := range v.p.gaps {
		if n <= v.p.scanned {
			gaps = append(gaps, n)
		}
	}
	slices.Sort(gaps)
	return Progress{len(v.p.sources), v.p.scanned, gaps}
}

type Answer struct {
	Status    string   `json:"status"`
	Version   int      `json:"version"`
	Progress  Progress `json:"progress"`
	Value     string   `json:"value,omitempty"`
	From      string   `json:"from,omitempty"`
	Until     string   `json:"until,omitempty"`
	Records   []Link   `json:"records,omitempty"`
	Sources   []string `json:"sources,omitempty"`
	Decisions []string `json:"decisions,omitempty"`
}

// Query folds a *published* assessment stream. A retraction removes a wrong
// transition, while an accepted stop produces a true empty interval. Candidate
// assessments do not cut a timeline. Equal-day conflicts have no arbitrary winner.
func (v View) Query(scope, anchor, at string) (Answer, error) {
	if !ids(scope, anchor) || !day(at) {
		return Answer{}, invalid("query")
	}
	a := Answer{Status: Pending, Version: v.p.version, Progress: v.Progress()}
	if a.Progress.Scanned < a.Progress.Head {
		return a, nil
	}
	for _, gap := range v.p.gaps {
		if !slices.Contains(gap.ExcludedAnchors, anchor) {
			return a, nil
		}
	}
	a.Status = Absent
	var active []Record
	for _, r := range v.p.latest {
		if r.Scope != scope || r.Anchor != anchor || r.Status == Candidate || r.Status == Retracted {
			continue
		}
		if r.ValidFrom > at {
			if a.Until == "" || r.ValidFrom < a.Until {
				a.Until = r.ValidFrom
			}
			continue
		}
		if r.ValidFrom > a.From {
			a.From = r.ValidFrom
			active = active[:0]
		}
		if r.ValidFrom == a.From {
			active = append(active, r)
		}
	}
	if len(active) == 0 {
		return a, nil
	}
	sources := map[string]bool{}
	for _, r := range active {
		a.Records = append(a.Records, Link{r.ID, r.Revision})
		if r.DecisionID != "" {
			a.Decisions = append(a.Decisions, r.DecisionID)
		}
		for _, e := range r.Evidence {
			sources[e.SourceID] = true
		}
		if r.Status == Disputed || r.Kind != active[0].Kind || r.Value != active[0].Value {
			a.Status = Disputed
		}
	}
	slices.SortFunc(a.Records, func(a, b Link) int { return cmp.Compare(a.ID, b.ID) })
	slices.Sort(a.Decisions)
	a.Sources = slices.Sorted(maps.Keys(sources))
	if a.Status != Disputed && active[0].Kind == State {
		a.Status, a.Value = Ready, active[0].Value
	}
	return a, nil
}
