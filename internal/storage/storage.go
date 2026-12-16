// Package storage puts the same logical ledger on two different physical
// stores. Each store is a single partition. No adapter writes to its peer.
package storage

import (
	"errors"
	"fmt"

	"memorystrata/internal/ledger"
)

type Store interface {
	load() (state, error)
	publish(previous state, next ledger.Snapshot) error
}

type state struct {
	snapshot ledger.Snapshot
	// A local compare-and-swap token. It is never part of a portable version.
	token string
}

type manifest struct {
	Format  string `json:"format"`
	Level   string `json:"level"`
	Version int    `json:"version"`
	SHA256  string `json:"package_sha256"`
}

var errCAS = errors.New("storage generation changed")

func corrupt(what string) error { return fmt.Errorf("%w: %s", ledger.ErrInvalid, what) }

func describe(s ledger.Snapshot) (manifest, error) {
	b, err := ledger.Export(s)
	if err != nil {
		return manifest{}, err
	}
	return manifest{s.Format, s.Level, s.Version(), ledger.SHA(b)}, nil
}

func check(m manifest, s ledger.Snapshot) error {
	got, err := describe(s)
	if err != nil {
		return err
	}
	if got != m {
		return corrupt("manifest mismatch")
	}
	return nil
}

func Snapshot(b Store) (ledger.Snapshot, error) {
	s, err := b.load()
	return s.snapshot, err
}

func Export(b Store) ([]byte, error) {
	s, err := Snapshot(b)
	if err != nil {
		return nil, err
	}
	return ledger.Export(s)
}

// Commit retries the local CAS only to re-check the logical operation ID.
// A different operation cannot be silently rebased.
func Commit(b Store, m ledger.Mutation) (ledger.Receipt, error) {
	for attempts := 0; attempts < 3; attempts++ {
		before, err := b.load()
		if err != nil {
			return ledger.Receipt{}, err
		}
		next, ack, err := before.snapshot.Apply(m)
		if err != nil {
			return ledger.Receipt{}, err
		}
		if next.Version() == before.snapshot.Version() {
			return ack, nil
		}
		err = b.publish(before, next)
		if errors.Is(err, errCAS) {
			continue
		}
		if err != nil {
			return ledger.Receipt{}, err
		}
		return ack, nil
	}
	return ledger.Receipt{}, errCAS
}

func RestoreGit(dir string, wire []byte) (*Git, error) {
	s, err := ledger.Import(wire)
	if err != nil {
		return nil, err
	}
	return NewGit(dir, s)
}

func RestoreSQLite(file string, wire []byte) (*SQLite, error) {
	s, err := ledger.Import(wire)
	if err != nil {
		return nil, err
	}
	return NewSQLite(file, s)
}
