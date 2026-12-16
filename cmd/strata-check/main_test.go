package main

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"testing"

	"memorystrata/internal/storage"
)

func TestCommandKeepsOnlyExplicitOutput(t *testing.T) {
	target := filepath.Join(t.TempDir(), "result")
	if err := run(target); err != nil {
		t.Fatal(err)
	}
	var first []byte
	for _, b := range []storage.Store{
		&storage.Git{Dir: filepath.Join(target, "private-source.git")},
		&storage.SQLite{File: filepath.Join(target, "private.sqlite")},
		&storage.Git{Dir: filepath.Join(target, "private-return.git")},
	} {
		exported, err := storage.Export(b)
		if err != nil {
			t.Fatal(err)
		}
		if first == nil {
			first = exported
		} else if !bytes.Equal(first, exported) {
			t.Fatal("portable bytes changed")
		}
	}
	if err := run(target); !errors.Is(err, os.ErrExist) {
		t.Fatal("accepted existing output path")
	}
}
