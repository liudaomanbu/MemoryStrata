package storage

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"testing"

	"memorystrata/internal/fixture"
	"memorystrata/internal/ledger"
)

func seed(t *testing.T, n int) ledger.Snapshot {
	t.Helper()
	s := ledger.Empty(ledger.Private)
	for _, m := range fixture.Private()[:n] {
		next, _, err := s.Apply(m)
		if err != nil {
			t.Fatal(err)
		}
		s = next
	}
	return s
}

func create(t *testing.T, kind string, s ledger.Snapshot) Store {
	t.Helper()
	dir := t.TempDir()
	if kind == "git" {
		b, err := NewGit(filepath.Join(dir, "sample.git"), s)
		if err != nil {
			t.Fatal(err)
		}
		return b
	}
	b, err := NewSQLite(filepath.Join(dir, "test #1 + 数据.sqlite"), s)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

func wire(t *testing.T, b Store) []byte {
	t.Helper()
	data, err := Export(b)
	if err != nil {
		t.Fatal(err)
	}
	return data
}

func TestRestoreToFreshTargetOnly(t *testing.T) {
	s := seed(t, 3)
	b, err := ledger.Export(s)
	if err != nil {
		t.Fatal(err)
	}
	d := t.TempDir()
	file := filepath.Join(d, "not-a-database")
	if err = os.WriteFile(file, []byte("keep"), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := RestoreSQLite(file, b); !errors.Is(err, os.ErrExist) {
		t.Fatalf("existing file: %v", err)
	}
	if _, err := RestoreGit(d, b); !errors.Is(err, os.ErrExist) {
		t.Fatalf("existing dir: %v", err)
	}
	if data, err := os.ReadFile(file); err != nil || string(data) != "keep" {
		t.Fatal("destination overwritten")
	}
	bad := bytes.Replace(b, []byte("confirm-b"), []byte("confirm-x"), 1)
	path := filepath.Join(d, "not-created")
	if _, err := RestoreSQLite(path, bad); !errors.Is(err, ledger.ErrInvalid) {
		t.Fatal(err)
	}
	if _, err := RestoreGit(path, bad); !errors.Is(err, ledger.ErrInvalid) {
		t.Fatal(err)
	}
	if _, err := os.Stat(path); !errors.Is(err, os.ErrNotExist) {
		t.Fatal("invalid input created a target")
	}
}

func TestMarkdownRelocationAndDamage(t *testing.T) {
	s := seed(t, 8)
	original, err := ledger.Export(s)
	if err != nil {
		t.Fatal(err)
	}
	const page = "scopes/launch/facts/b/r000001.md"
	files, err := render(s)
	if err != nil {
		t.Fatal(err)
	}
	files["scopes/launch/facts/new-title.md"] = files[page]
	delete(files, page)
	restored, err := parseTree(files)
	if err != nil {
		t.Fatal(err)
	}
	after, err := ledger.Export(restored)
	if err != nil || !bytes.Equal(original, after) {
		t.Fatal("a path was used as identity")
	}
	for _, tc := range []struct {
		name  string
		alter func(map[string][]byte)
	}{
		{"duplicate", func(f map[string][]byte) { f["scopes/launch/facts/other.md"] = f[page] }},
		{"wrong-scope", func(f map[string][]byte) { f["scopes/wrong/facts/b.md"] = f[page]; delete(f, page) }},
		{"inbox-leak", func(f map[string][]byte) {
			old := "scopes/launch/inbox/guess/r000001.md"
			f["scopes/launch/facts/guess/r000001.md"] = f[old]
			delete(f, old)
		}},
		{"orphan", func(f map[string][]byte) { f["extra.json"] = []byte("{}") }},
		{"missing-decision", func(f map[string][]byte) { delete(f, "decisions/confirm-b.json") }},
		{"missing-version", func(f map[string][]byte) { delete(f, "manifest/000002.json") }},
		{"missing-attachment", func(f map[string][]byte) { delete(f, "objects/"+s.History[2].Request.Sources[0].SHA256+".bin") }},
		{"changed-body", func(f map[string][]byte) { f[page] = append(f[page], '!') }},
		{"lost-extension", func(f map[string][]byte) {
			f[page] = bytes.Replace(f[page], []byte("9007199254740993"), []byte("9007199254740992"), 1)
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			files, err := render(s)
			if err != nil {
				t.Fatal(err)
			}
			tc.alter(files)
			if _, err = parseTree(files); !errors.Is(err, ledger.ErrInvalid) {
				t.Errorf("damage accepted: %v", err)
			}
		})
	}
}

func TestSQLiteDetectsPhysicalDamage(t *testing.T) {
	original := seed(t, 3)
	for _, tc := range []struct{ name, sql string }{
		{"lost-receipt", `UPDATE operations SET receipt='{}' WHERE version=3`},
		{"raw-bytes", `UPDATE sources SET bytes=x'ABCD' WHERE seq=1`},
		{"missing-version", `DELETE FROM record_versions WHERE id='b'`},
		{"changed-identity", `UPDATE record_versions SET id='alias' WHERE id='a'`},
		{"missing-decision", `DELETE FROM decisions`},
		{"frontier", `UPDATE manifest SET version=99`},
		{"partition", `UPDATE manifest SET level='sensitive'`},
	} {
		t.Run(tc.name, func(t *testing.T) {
			b := create(t, "sqlite", original).(*SQLite)
			db, err := b.open()
			if err != nil {
				t.Fatal(err)
			}
			res, err := db.Exec(tc.sql)
			if err != nil {
				t.Fatal(err)
			}
			if n, err := res.RowsAffected(); err != nil || n != 1 {
				t.Fatal("negative control had no effect")
			}
			if err = db.Close(); err != nil {
				t.Fatal(err)
			}
			if _, err = Export(b); !errors.Is(err, ledger.ErrInvalid) {
				t.Fatalf("bad export: %v", err)
			}
			if _, err = Commit(b, fixture.Private()[2]); !errors.Is(err, ledger.ErrInvalid) {
				t.Fatalf("allowed retry on corrupt store: %v", err)
			}
		})
	}
}

func TestReceiptLossWithRehashedEnvelope(t *testing.T) {
	s := seed(t, 3)
	s.History[2].Receipt = ledger.Receipt{}
	content, err := json.Marshal(s)
	if err != nil {
		t.Fatal(err)
	}
	// A vacuous test would only trip the outer checksum. Here it is valid.
	bad, err := json.Marshal(map[string]any{"snapshot": s, "sha256": ledger.SHA(content)})
	if err != nil {
		t.Fatal(err)
	}
	if _, err = ledger.Import(bad); !errors.Is(err, ledger.ErrInvalid) || !strings.Contains(err.Error(), "receipt") {
		t.Fatalf("expected receipt-specific rejection: %v", err)
	}
}

func TestConcurrentPublish(t *testing.T) {
	for _, kind := range []string{"git", "sqlite"} {
		for _, mode := range []string{"different", "same", "collision"} {
			t.Run(kind+"/"+mode, func(t *testing.T) {
				s := seed(t, 2)
				b := create(t, kind, s)
				ops := [2]ledger.Mutation{fixture.Private()[2], fixture.Private()[2]}
				if mode == "different" {
					ops[1].ID = "other"
				}
				if mode != "same" {
					ops[1].Records[0].Body = "alternative"
				}
				begin := make(chan struct{})
				type result struct {
					ack ledger.Receipt
					err error
				}
				results := make(chan result, 2)
				for _, op := range ops {
					go func() {
						<-begin
						ack, err := Commit(b, op)
						results <- result{ack, err}
					}()
				}
				close(begin)
				a, c := <-results, <-results
				if a.err != nil {
					a, c = c, a
				}
				if a.err != nil || a.ack.Version != 3 {
					t.Fatalf("no winner: %v %v", a.err, c.err)
				}
				switch mode {
				case "different":
					if !errors.Is(c.err, ledger.ErrStale) {
						t.Errorf("expected conflict: %v", c.err)
					}
				case "collision":
					if !errors.Is(c.err, ledger.ErrReuse) {
						t.Errorf("expected ID reuse: %v", c.err)
					}
				case "same":
					if c.err != nil || !reflect.DeepEqual(a.ack, c.ack) {
						t.Errorf("non-idempotent: %v", c.err)
					}
				}
				snapshot, err := Snapshot(b)
				if err != nil || snapshot.Version() != 3 || !reflect.DeepEqual(snapshot.History[2].Receipt, a.ack) {
					t.Fatalf("torn publish: %v", err)
				}
			})
		}
	}
}

func TestFreshGitImportsFullHistoryWithoutOriginalCommits(t *testing.T) {
	src := create(t, "sqlite", seed(t, 8))
	b := wire(t, src)
	g, err := RestoreGit(filepath.Join(t.TempDir(), "fresh.git"), b)
	if err != nil {
		t.Fatal(err)
	}
	out, err := g.run("", "", "rev-list", "--count", published)
	if err != nil || strings.TrimSpace(string(out)) != "1" {
		t.Fatalf("physical Git history: %s %v", out, err)
	}
	if !bytes.Equal(b, wire(t, g)) {
		t.Fatal("logical history depended on Git commits")
	}
}

func TestSnapshotPreservesUnknownExtensionsAndPhysicalSeparation(t *testing.T) {
	s := seed(t, 8)
	x := fixture.Sensitive()[0]
	high, _, err := ledger.Empty(ledger.Sensitive).Apply(x)
	if err != nil {
		t.Fatal(err)
	}
	lowContent := s.History[2].Request.Records[0]
	for _, kind := range []string{"git", "sqlite"} {
		t.Run(kind, func(t *testing.T) {
			lower := create(t, kind, s)
			upper := create(t, kind, high)
			lo, hi := wire(t, lower), wire(t, upper)
			if bytes.Contains(lo, []byte(x.Records[0].Value)) || bytes.Contains(lo, []byte(x.Sources[0].SHA256)) || bytes.Contains(hi, []byte("confirm-b")) {
				t.Fatal("partition overlap")
			}
			snapshot, err := Snapshot(lower)
			if err != nil {
				t.Fatal(err)
			}
			r := snapshot.History[2].Request.Records[0]
			if !reflect.DeepEqual(lowContent, r) {
				t.Fatal("opaque annotations, body or version changed")
			}
			refs, err := snapshot.Scan(0, 8)
			if err != nil || len(refs) != 8 || !slices.Contains(refs[7].Affected, "source:r-102") {
				t.Fatal("incomplete audit scan")
			}
		})
	}
}

// A language-independent, human-readable fixture pins the inputs and outputs.
// It is intentionally not regenerated during tests.
func TestPortableReferenceVector(t *testing.T) {
	raw, err := os.ReadFile("../../testdata/late-v3.json")
	if err != nil {
		t.Fatal(err)
	}
	s, err := ledger.Import(raw)
	if err != nil {
		t.Fatal(err)
	}
	fixtureBytes, err := ledger.Export(s)
	if err != nil {
		t.Fatal(err)
	}
	const expected = "7fec3a28ce8f44b77140710908cea7d980a7a0e04915647aa3651a6c407ed956"
	if ledger.SHA(fixtureBytes) != expected {
		t.Fatal("reference vector changed")
	}
	built, err := ledger.Export(seed(t, 3))
	if err != nil || !bytes.Equal(fixtureBytes, built) {
		t.Fatal("generated events differ from reference")
	}
	g, err := RestoreGit(filepath.Join(t.TempDir(), "reference.git"), raw)
	if err != nil {
		t.Fatal(err)
	}
	db, err := RestoreSQLite(filepath.Join(t.TempDir(), "reference.sqlite"), raw)
	if err != nil {
		t.Fatal(err)
	}
	for _, b := range []Store{g, db} {
		got, err := Commit(b, s.History[2].Request)
		if err != nil || !reflect.DeepEqual(got, s.History[2].Receipt) {
			t.Fatalf("vector retry: %v", err)
		}
		if !bytes.Equal(wire(t, b), fixtureBytes) {
			t.Fatal("fixture changed after restore")
		}
	}
}
