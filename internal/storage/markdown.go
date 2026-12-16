package storage

import (
	"bytes"
	"encoding/json"
	"fmt"
	"path"
	"strings"

	"memorystrata/internal/ledger"
)

// Git's own history is optional transport history. The tree at *one* commit
// contains all logical versions, including the full operation receipts.
type publication struct {
	Header    ledger.Commit `json:"header"`
	Sources   []string      `json:"sources,omitempty"`
	Records   []ledger.Link `json:"records,omitempty"`
	Decisions []string      `json:"decisions,omitempty"`
}

func render(s ledger.Snapshot) (map[string][]byte, error) {
	m, err := describe(s)
	if err != nil {
		return nil, err
	}
	files := map[string][]byte{}
	put := func(name string, v any) error {
		b, err := json.MarshalIndent(v, "", "  ")
		if err == nil {
			files[name] = append(b, '\n')
		}
		return err
	}
	if err = put("manifest/header.json", m); err != nil {
		return nil, err
	}
	for _, c := range s.History {
		op := publication{Header: c}
		x := &op.Header.Request
		x.Sources, x.Records, x.Decisions = nil, nil, nil
		for _, src := range c.Request.Sources {
			op.Sources = append(op.Sources, src.ID)
			files["objects/"+src.SHA256+".bin"] = src.Bytes
			src.Bytes = nil
			if err = put("raw/"+src.ID+".json", src); err != nil {
				return nil, err
			}
		}
		for _, d := range c.Request.Decisions {
			op.Decisions = append(op.Decisions, d.ID)
			if err = put("decisions/"+d.ID+".json", d); err != nil {
				return nil, err
			}
		}
		for _, r := range c.Request.Records {
			op.Records = append(op.Records, ledger.Link{ID: r.ID, Revision: r.Revision})
			area := "facts"
			if r.Status == ledger.Candidate {
				area = "inbox"
			}
			file := fmt.Sprintf("scopes/%s/%s/%s/r%06d.md", r.Scope, area, r.ID, r.Revision)
			body := r.Body
			r.Body = ""
			meta, err := json.MarshalIndent(r, "", "  ")
			if err != nil {
				return nil, err
			}
			// JSON is a YAML 1.2 subset. Never normalize the user-written body.
			files[file] = []byte("---\n" + string(meta) + "\n---\n" + body)
		}
		if err = put(fmt.Sprintf("manifest/%06d.json", c.Receipt.Version), op); err != nil {
			return nil, err
		}
	}
	return files, nil
}

func parseMarkdown(b []byte) (ledger.Record, error) {
	var r ledger.Record
	b, ok := bytes.CutPrefix(b, []byte("---\n"))
	if !ok {
		return r, corrupt("missing front matter")
	}
	meta, body, ok := bytes.Cut(b, []byte("\n---\n"))
	// Drop only serializer indentation; opaque JSON numbers must never become floats.
	var compact bytes.Buffer
	if !ok || json.Compact(&compact, meta) != nil || ledger.Strict(compact.Bytes(), &r) != nil || r.Body != "" {
		return r, corrupt("invalid front matter")
	}
	r.Body = string(body)
	return r, nil
}

func parseTree(files map[string][]byte) (ledger.Snapshot, error) {
	var m manifest
	var empty ledger.Snapshot
	if err := ledger.Strict(files["manifest/header.json"], &m); err != nil {
		return empty, err
	}
	delete(files, "manifest/header.json")
	if m.Version < 0 || m.Version > len(files) {
		return empty, corrupt("manifest size")
	}
	records := map[ledger.Link]ledger.Record{}
	for name, b := range files {
		if !strings.HasPrefix(name, "scopes/") || !strings.HasSuffix(name, ".md") {
			continue
		}
		r, err := parseMarkdown(b)
		if err != nil {
			return empty, err
		}
		ref := ledger.Link{ID: r.ID, Revision: r.Revision}
		if _, found := records[ref]; found {
			return empty, corrupt("duplicate Markdown identity")
		}
		// File names are not identities. Moving a page inside the same
		// scope/area works; conflicting scope or candidate placement fails.
		area := "facts"
		if r.Status == ledger.Candidate {
			area = "inbox"
		}
		if !strings.HasPrefix(name, "scopes/"+r.Scope+"/"+area+"/") || path.Clean(name) != name {
			return empty, corrupt("Markdown scope conflict")
		}
		records[ref] = r
		delete(files, name)
	}
	s := ledger.Snapshot{Format: m.Format, Level: m.Level}
	used := map[string]bool{}
	for i := 1; i <= m.Version; i++ {
		var entry publication
		name := fmt.Sprintf("manifest/%06d.json", i)
		if err := ledger.Strict(files[name], &entry); err != nil {
			return empty, err
		}
		delete(files, name)
		x := &entry.Header.Request
		if x.Sources != nil || x.Decisions != nil || x.Records != nil {
			return empty, corrupt("duplicated inline records")
		}
		for _, id := range entry.Sources {
			srcPath := "raw/" + id + ".json"
			var src ledger.Source
			if ledger.Strict(files[srcPath], &src) != nil || src.ID != id || src.Bytes != nil {
				return empty, corrupt("source metadata")
			}
			delete(files, srcPath)
			blob := "objects/" + src.SHA256 + ".bin"
			src.Bytes = files[blob]
			used[blob] = true
			x.Sources = append(x.Sources, src)
		}
		for _, id := range entry.Decisions {
			file := "decisions/" + id + ".json"
			var d ledger.Decision
			if ledger.Strict(files[file], &d) != nil || d.ID != id {
				return empty, corrupt("decision metadata")
			}
			delete(files, file)
			x.Decisions = append(x.Decisions, d)
		}
		for _, ref := range entry.Records {
			r, ok := records[ref]
			if !ok {
				return empty, corrupt("missing Markdown version")
			}
			delete(records, ref)
			x.Records = append(x.Records, r)
		}
		s.History = append(s.History, entry.Header)
	}
	for name := range used {
		delete(files, name)
	}
	if len(files) != 0 || len(records) != 0 {
		return empty, corrupt("unreferenced files")
	}
	if err := check(m, s); err != nil {
		return empty, err
	}
	return s, nil
}
