// Package ledger describes the portable, partition-local experiment.
// No filesystem addresses, Git object IDs or database rowids appear here.
package ledger

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
)

const Format = "memorystrata.p12/1"
const (
	Private   = "private"
	Sensitive = "sensitive"
	Accepted  = "accepted"
	Candidate = "candidate"
	Disputed  = "disputed"
	Retracted = "retracted"
	State     = "state"
	Stop      = "stop"
)

var (
	ErrInvalid = errors.New("invalid snapshot or operation")
	ErrReuse   = errors.New("operation ID reused with different content")
	ErrStale   = errors.New("base version is stale")
	ErrCutoff  = errors.New("version does not exist; enumerate the snapshot again")
)

// Gap describes a known failed receipt. Only authoritative negative evidence can
// exempt an anchor. An empty set means relevance is unknown, not irrelevant.
type Gap struct {
	Reason          string   `json:"reason"`
	RetryWhen       string   `json:"retry_when"`
	ExcludedAnchors []string `json:"excluded_anchors,omitempty"`
}

// A repeated delivery can have identical bytes but a different ID and sequence.
// Issued is a UTC instant or "unknown"; arrival never substitutes for issue time.
type Source struct {
	ID       string `json:"receipt_id"`
	Sequence int    `json:"seq"`
	Origin   string `json:"origin"`
	Edition  string `json:"edition"`
	Issued   string `json:"issued"`
	Received string `json:"received"`
	SHA256   string `json:"sha256"`
	Bytes    []byte `json:"bytes,omitempty"`
	Gap      *Gap   `json:"gap,omitempty"`
}

type Evidence struct {
	SourceID  string `json:"source"`
	Fragment  string `json:"fragment"`
	Group     string `json:"event_group"`
	Direction string `json:"direction"`
	Grade     string `json:"grade"`
}

type Link struct {
	ID       string `json:"id"`
	Revision int    `json:"revision"`
}

// Decision is an immutable, synthetic human review. Its identity and the
// sources reviewed are distinct from the probability of the proposition.
type Decision struct {
	ID       string   `json:"id"`
	Target   Link     `json:"target"`
	Reviewed []string `json:"reviewed"`
	Reviewer string   `json:"reviewer"`
	At       string   `json:"at"`
	Reason   string   `json:"reason"`
}

// Record represents one published assessment, NOT a scoring rule. State
// transitions have day precision within the named time zone. Later revisions
// correct the same interpretation; new transitions get a new ID.
type Record struct {
	ID         string     `json:"id"`
	Revision   int        `json:"revision"`
	Kind       string     `json:"kind"`
	Level      string     `json:"level"`
	Scope      string     `json:"scope"`
	Anchor     string     `json:"anchor"`
	ValidFrom  string     `json:"valid_from"`
	Zone       string     `json:"timezone"`
	Value      string     `json:"value,omitempty"`
	Status     string     `json:"status"`
	Confidence *float64   `json:"confidence"`
	Created    string     `json:"created_at"`
	Updated    string     `json:"updated_at"`
	Author     string     `json:"author"`
	DecisionID string     `json:"decision,omitempty"`
	Evidence   []Evidence `json:"evidence"`
	Links      []Link     `json:"links,omitempty"`
	Body       string     `json:"body,omitempty"`
	// Unknown, non-semantic fields travel here, without conversion to float64.
	Extra map[string]json.RawMessage `json:"extensions,omitempty"`
}

type Mutation struct {
	ID        string     `json:"operation_id"`
	Base      int        `json:"base"`
	Level     string     `json:"level"`
	At        string     `json:"published_at"`
	Policy    string     `json:"policy"`
	Sources   []Source   `json:"sources,omitempty"`
	Records   []Record   `json:"records,omitempty"`
	Decisions []Decision `json:"decisions,omitempty"`
	ScanTo    int        `json:"scan_to,omitempty"`
	Resolve   []int      `json:"resolve,omitempty"`
}

type Receipt struct {
	ID       string   `json:"operation_id"`
	Version  int      `json:"version"`
	Previous string   `json:"previous_receipt_sha256"`
	Payload  string   `json:"payload_sha256"`
	Affected []string `json:"affected"`
}

type Commit struct {
	Request Mutation `json:"request"`
	Receipt Receipt  `json:"receipt"`
}

type Snapshot struct {
	Format  string   `json:"format"`
	Level   string   `json:"level"`
	History []Commit `json:"history,omitempty"`
}

func Empty(level string) Snapshot { return Snapshot{Format: Format, Level: level} }
func (s Snapshot) Version() int   { return len(s.History) }

func SHA(b []byte) string {
	h := sha256.Sum256(b)
	return hex.EncodeToString(h[:])
}
