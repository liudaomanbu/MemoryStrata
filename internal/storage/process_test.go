package storage

import (
	"bytes"
	"encoding/json"
	"errors"
	"flag"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"testing"

	"memorystrata/internal/fixture"
	"memorystrata/internal/ledger"
)

const beforeCommit = 42
const afterCommit = 43

func reopen(kind, path string) Store {
	if kind == "git" {
		return &Git{Dir: path}
	}
	return &SQLite{File: path}
}

// A separate OS process reopens the store on each leg. In the interrupted
// branches, os.Exit deliberately bypasses all deferred cleanup.
func child(t *testing.T, args []string) {
	t.Helper()
	kind, phase, path := args[1], args[2], args[3]
	b := reopen(kind, path)
	op := fixture.Private()[2]
	switch phase {
	case "prepare":
		s, err := b.load()
		if err != nil {
			t.Fatal(err)
		}
		next, _, err := s.snapshot.Apply(op)
		if err != nil {
			t.Fatal(err)
		}
		switch q := b.(type) {
		case *Git:
			if _, err = q.stage(s.token, next); err != nil {
				t.Fatal(err)
			}
			// Fully formed Git objects exist, but the public ref is still old.
		case *SQLite:
			db, err := q.open()
			if err != nil {
				t.Fatal(err)
			}
			tx, err := db.Begin()
			if err != nil {
				t.Fatal(err)
			}
			m, err := describe(next)
			if err != nil {
				t.Fatal(err)
			}
			if _, err = tx.Exec("UPDATE manifest SET version=?,digest=?", m.Version, m.SHA256); err != nil {
				t.Fatal(err)
			}
			if err = insertCommit(tx, next.History[2]); err != nil {
				t.Fatal(err)
			}
			if _, err = readSQL(tx); err != nil {
				t.Fatal(err)
			}
			// No Commit or Rollback. The process dies with a live transaction.
		}
		os.Exit(beforeCommit)
	case "commit":
		if _, err := Commit(b, op); err != nil {
			t.Fatal(err)
		}
		os.Exit(afterCommit) // never deliver the response to the client
	case "migrate":
		data, err := Export(b)
		if err != nil {
			t.Fatal(err)
		}
		if kind == "git" {
			_, err = RestoreSQLite(args[4], data)
		} else {
			_, err = RestoreGit(args[4], data)
		}
		if err != nil {
			t.Fatal(err)
		}
	case "retry":
		ack, err := Commit(b, op)
		if err != nil {
			t.Fatal(err)
		}
		changed := fixture.Private()[2]
		changed.Records[0].Body += "different"
		if _, err = Commit(b, changed); !errors.Is(err, ledger.ErrReuse) {
			t.Fatal("changed operation", err)
		}
		stale := fixture.Private()[3]
		stale.Base = 2
		if _, err = Commit(b, stale); !errors.Is(err, ledger.ErrStale) {
			t.Fatal("new stale operation", err)
		}
		if err = json.NewEncoder(os.Stdout).Encode(ack); err != nil {
			t.Fatal(err)
		}
	default:
		t.Fatal("unknown phase")
	}
	os.Exit(0)
}

func runChild(t *testing.T, kind, phase, path, dst string, exit int) []byte {
	t.Helper()
	cmd := exec.Command(os.Args[0], "-test.run=^TestProcessBoundary$", "--", "synthetic-worker", kind, phase, path, dst)
	out, err := cmd.CombinedOutput()
	if cmd.ProcessState == nil || cmd.ProcessState.ExitCode() != exit {
		t.Fatalf("%s %s: %v (want exit %d) %s", kind, phase, err, exit, out)
	}
	return out
}

func TestProcessBoundary(t *testing.T) {
	if args := flag.Args(); len(args) == 5 && args[0] == "synthetic-worker" {
		child(t, args)
		return
	}
	for _, start := range []string{"git", "sqlite"} {
		t.Run(start, func(t *testing.T) {
			dir := t.TempDir()
			path := filepath.Join(dir, "source")
			base := seed(t, 2)
			var err error
			if start == "git" {
				_, err = NewGit(path, base)
			} else {
				_, err = NewSQLite(path, base)
			}
			if err != nil {
				t.Fatal(err)
			}
			old := wire(t, reopen(start, path))
			runChild(t, start, "prepare", path, "", beforeCommit)
			if !bytes.Equal(old, wire(t, reopen(start, path))) {
				t.Fatal("unpublished state visible")
			}
			out := runChild(t, start, "commit", path, "", afterCommit)
			if len(out) != 0 {
				t.Fatalf("client received an acknowledgement: %q", out)
			}
			want := seed(t, 3)
			expected, err := ledger.Export(want)
			if err != nil {
				t.Fatal(err)
			}
			if !bytes.Equal(expected, wire(t, reopen(start, path))) {
				t.Fatal("not durable after loss of reply")
			}
			kind := start
			for _, leg := range []string{"target", "return"} {
				destination := filepath.Join(dir, leg)
				runChild(t, kind, "migrate", path, destination, 0)
				if kind == "git" {
					kind = "sqlite"
				} else {
					kind = "git"
				}
				path = destination
				raw := runChild(t, kind, "retry", path, "", 0)
				var got ledger.Receipt
				if err = json.Unmarshal(raw, &got); err != nil {
					t.Fatal(err)
				}
				if !reflect.DeepEqual(got, want.History[2].Receipt) || !bytes.Equal(expected, wire(t, reopen(kind, path))) {
					t.Fatalf("wrong receipt or extra write after %s: %+v", leg, got)
				}
			}
		})
	}
}
