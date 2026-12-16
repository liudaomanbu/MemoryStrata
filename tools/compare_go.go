package main

import (
	"encoding/json"
	"fmt"
	"math"
	"memorystrata/internal/ledger"
	"memorystrata/internal/storage"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"time"
)

type timings struct {
	P50 float64 `json:"p50_ms"`
	P95 float64 `json:"p95_ms"`
}

func must(err error) {
	if err != nil {
		panic(err)
	}
}
func measure(n int, f func() error) timings {
	must(f())
	v := make([]float64, n)
	for i := range v {
		then := time.Now()
		must(f())
		v[i] = float64(time.Since(then)) / 1e6
	}
	slices.Sort(v)
	return timings{v[n/2], v[int(math.Ceil(.95*float64(n)))-1]}
}

func main() {
	root, err := os.MkdirTemp("", "go-compare-")
	must(err)
	defer os.RemoveAll(root)
	results := make([]map[string]any, 0)
	for i, name := range os.Args[1:] {
		data, err := os.ReadFile(name)
		must(err)
		s, err := ledger.Import(data)
		must(err)
		p, err := s.At(s.Version())
		must(err)
		db, err := storage.RestoreSQLite(filepath.Join(root, fmt.Sprintf("%d.sqlite", i)), data)
		must(err)
		query := func(v ledger.View) error { _, err := v.Query("launch", "launch.channel", "2031-03-06"); return err }
		results = append(results, map[string]any{
			"sources": p.Progress().Head, "bytes": len(data),
			"verify_wire": measure(15, func() error { _, e := ledger.Import(data); return e }),
			"sqlite_open_load_query": measure(15, func() error {
				s, e := storage.Snapshot(db)
				if e != nil {
					return e
				}
				v, e := s.At(s.Version())
				if e != nil {
					return e
				}
				return query(v)
			}),
			"already_loaded_query": measure(100, func() error { return query(p) }),
		})
	}
	must(json.NewEncoder(os.Stdout).Encode(map[string]any{"go": runtime.Version(), "platform": runtime.GOOS + "/" + runtime.GOARCH, "sources": results, "samples": 15}))
}
