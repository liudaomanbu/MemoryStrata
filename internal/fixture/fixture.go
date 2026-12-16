// Package fixture contains made-up inputs only. No scoring rule is fitted or
// executed. All assessment statuses are explicit inputs to the migration test.
package fixture

import (
	"encoding/json"
	"fmt"

	"memorystrata/internal/ledger"
)

const (
	Project    = "launch"
	Channel    = "launch.channel"
	Docs       = "manual"
	Format     = "manual.format"
	GapVersion = 8
)

func Day(d int) string     { return fmt.Sprintf("2031-03-%02d", d) }
func Instant(d int) string { return Day(d) + "T10:00:00Z" }

func operation(n, day int) ledger.Mutation {
	return ledger.Mutation{ID: fmt.Sprintf("o-%d", n), Base: n - 1, Level: ledger.Private, At: Instant(day), Policy: "synthetic-v1"}
}

func source(n int, id, at string) ledger.Source {
	b := []byte("synthetic\x00" + id + "\n样本\r\n\xff")
	return ledger.Source{ID: id, Sequence: n, Origin: "dispatch", Edition: "v1", Issued: "unknown", Received: at, SHA256: ledger.SHA(b), Bytes: b}
}

func evidence(source string) ledger.Evidence {
	return ledger.Evidence{SourceID: source, Fragment: "page-1", Group: "event-" + source, Direction: "for", Grade: "direct"}
}

func state(id, value string, day int, m ledger.Mutation, sourceID string) ledger.Record {
	p := 0.91
	return ledger.Record{
		ID: id, Revision: 1, Kind: ledger.State, Level: m.Level, Scope: Project, Anchor: Channel,
		Value: value, ValidFrom: Day(day), Zone: "Asia/Shanghai", Status: ledger.Accepted,
		Confidence: &p, Author: "fixture", Created: m.At, Updated: m.At,
		Evidence: []ledger.Evidence{evidence(sourceID)}, Body: "Synthetic transition " + id + ".\n",
	}
}

func decision(id string, r ledger.Record, reviewed ...string) ledger.Decision {
	return ledger.Decision{
		ID: id, Target: ledger.Link{ID: r.ID, Revision: r.Revision}, At: r.Updated,
		Reviewer: "synthetic-reviewer", Reviewed: reviewed, Reason: "Reviewed the listed synthetic reports.",
	}
}

// Private returns publications 1–8 plus three independent recovery steps.
// The migration point includes a live unresolved gap even though S == H.
func Private() []ledger.Mutation {
	a := operation(1, 1)
	a.Sources = []ledger.Source{source(1, "r-a", a.At)}
	a.ScanTo = 1
	a.Records = []ledger.Record{state("a", "A", 1, a, "r-a")}

	c := operation(2, 8)
	c.Sources = []ledger.Source{source(2, "r-c", c.At)}
	c.ScanTo = 2
	c.Records = []ledger.Record{state("c", "C", 8, c, "r-c")}

	b := operation(3, 10)
	b.Sources = []ledger.Source{source(3, "r-b", b.At)}
	b.ScanTo = 3
	late := state("b", "B", 5, b, "r-b")
	low := 0.17 // synthetic low score, not a proposed product threshold
	late.Confidence = &low
	late.DecisionID = "confirm-b"
	late.Body = "人工复核：原件迟到。\r\n\r\n---\nKeep body whitespace.  \n"
	late.Extra = map[string]json.RawMessage{"future": json.RawMessage(`{"counter":9007199254740993,"tags":["白盒",null,false]}`)}
	b.Records = []ledger.Record{late}
	b.Decisions = []ledger.Decision{decision(late.DecisionID, late, "r-b")}

	stop := operation(4, 11)
	stop.Sources = []ledger.Source{source(4, "r-stop", stop.At)}
	stop.ScanTo = 4
	end := state("end", "", 7, stop, "r-stop")
	end.Kind = ledger.Stop
	stop.Records = []ledger.Record{end}

	correction := operation(5, 12)
	correction.Sources = []ledger.Source{source(5, "r-correction", correction.At)}
	correction.ScanTo = 5
	end.Revision = 2
	end.Updated = correction.At
	end.Status = ledger.Retracted
	end.Evidence = []ledger.Evidence{evidence("r-correction")}
	end.Body = "The stop was extracted in error; it was never a real transition."
	correction.Records = []ledger.Record{end}

	conflict := operation(6, 13)
	duplicate := source(7, "r-b-again", conflict.At)
	duplicate.Bytes = append([]byte(nil), b.Sources[0].Bytes...)
	duplicate.SHA256 = b.Sources[0].SHA256
	conflict.Sources = []ledger.Source{source(6, "r-z", conflict.At), duplicate}
	conflict.ScanTo = 7
	other := state("z", "Z", 5, conflict, "r-z")
	other.Status = ledger.Disputed
	guess := state("guess", "UNCONFIRMED", 6, conflict, "r-b-again")
	guess.Status = ledger.Candidate
	guess.Confidence = nil                // unknown is not zero
	guess.Evidence[0].Group = "event-r-b" // different deliveries, shared underlying event
	conflict.Records = []ledger.Record{other, guess}

	resolve := operation(7, 14)
	other.Revision = 2
	other.Status = ledger.Retracted
	other.Updated = resolve.At
	other.DecisionID = "review-conflict"
	other.Body = "Reviewed both reports; withdraw this competing interpretation."
	resolve.Decisions = []ledger.Decision{decision(other.DecisionID, other, "r-b", "r-z")}
	resolve.Records = []ledger.Record{other}

	batch := operation(8, 15)
	for n := 8; n <= 103; n++ {
		src := source(n, fmt.Sprintf("r-%d", n), batch.At)
		if n == 102 {
			src.Gap = &ledger.Gap{
				Reason: "decoder failed", RetryWhen: "decoder repaired",
				ExcludedAnchors: []string{Format},
			}
		}
		batch.Sources = append(batch.Sources, src)
	}
	batch.ScanTo = 103
	doc := state("format", "markdown", 15, batch, "r-103")
	doc.Scope, doc.Anchor = Docs, Format
	// Navigational reference to a pinned version, not implicit read permission.
	doc.Links = []ledger.Link{{ID: "b", Revision: 1}}
	batch.Records = []ledger.Record{doc}

	repaired := operation(9, 16)
	repaired.Resolve = []int{102}
	repaired.Records = []ledger.Record{state("d", "D", 18, repaired, "r-102")}

	pending := operation(10, 19)
	pending.Sources = []ledger.Source{source(104, "r-104", pending.At)}
	scanned := operation(11, 20)
	scanned.ScanTo = 104
	return []ledger.Mutation{a, c, b, stop, correction, conflict, resolve, batch, repaired, pending, scanned}
}

// Sensitive is a physically separate partition and deliberately reuses IDs.
// These are canaries for accidental copying, NOT confidential inputs.
func Sensitive() []ledger.Mutation {
	m := operation(1, 2)
	m.Level = ledger.Sensitive
	m.Sources = []ledger.Source{source(1, "r-a", m.At)}
	m.Sources[0].Bytes = []byte("synthetic-sensitive-blob")
	m.Sources[0].SHA256 = ledger.SHA(m.Sources[0].Bytes)
	m.ScanTo = 1
	r := state("a", "SENSITIVE-CANARY", 2, m, "r-a")
	r.Scope = "studio"
	r.Anchor = "studio.signal"
	m.Records = []ledger.Record{r}
	return []ledger.Mutation{m}
}
