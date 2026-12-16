package storage

import (
	"database/sql"
	"encoding/json"
	"net/url"
	"os"
	"path/filepath"
	"strings"

	_ "modernc.org/sqlite"

	"memorystrata/internal/ledger"
)

// SQLite has its own importer. No Git paths, Markdown parser or working tree
// are needed. Large blobs and bodies are separate from their JSON metadata.
type SQLite struct{ File string }

const schema = `
CREATE TABLE manifest(
  singleton INTEGER PRIMARY KEY CHECK(singleton=1),
  format TEXT NOT NULL, level TEXT NOT NULL, version INTEGER NOT NULL,
  digest TEXT NOT NULL
) STRICT;
CREATE TABLE operations(
  version INTEGER PRIMARY KEY, operation_id TEXT UNIQUE NOT NULL,
  request TEXT NOT NULL, receipt TEXT NOT NULL
) STRICT;
CREATE TABLE sources(
  seq INTEGER PRIMARY KEY, source_id TEXT UNIQUE NOT NULL,
  version INTEGER NOT NULL REFERENCES operations, metadata TEXT NOT NULL, bytes BLOB NOT NULL
) STRICT;
CREATE TABLE record_versions(
  id TEXT NOT NULL, revision INTEGER NOT NULL, version INTEGER NOT NULL REFERENCES operations,
  ordinal INTEGER NOT NULL, metadata TEXT NOT NULL, body TEXT NOT NULL,
  PRIMARY KEY(id,revision), UNIQUE(version,ordinal)
) STRICT;
CREATE TABLE decisions(
  id TEXT PRIMARY KEY, version INTEGER NOT NULL REFERENCES operations, ordinal INTEGER NOT NULL,
  document TEXT NOT NULL, UNIQUE(version,ordinal)
) STRICT;
`

func NewSQLite(file string, s ledger.Snapshot) (*SQLite, error) {
	if err := s.Validate(); err != nil {
		return nil, err
	}
	abs, err := filepath.Abs(file)
	if err != nil {
		return nil, err
	}
	f, err := os.OpenFile(abs, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return nil, err
	}
	if err = f.Close(); err != nil {
		return nil, err
	}
	db := &SQLite{abs}
	if err = db.publish(state{}, s); err != nil {
		return nil, err
	}
	return db, nil
}

func (q *SQLite) open() (*sql.DB, error) {
	abs, err := filepath.Abs(q.File)
	if err != nil {
		return nil, err
	}
	p := filepath.ToSlash(abs)
	if !strings.HasPrefix(p, "/") {
		p = "/" + p
	}
	u := url.URL{Scheme: "file", Path: p}
	args := url.Values{"mode": {"rw"}, "_pragma": {"foreign_keys(1)", "busy_timeout(5000)"}}
	u.RawQuery = args.Encode()
	db, err := sql.Open("sqlite", u.String())
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(1)
	return db, nil
}

func (q *SQLite) load() (state, error) {
	db, err := q.open()
	if err != nil {
		return state{}, err
	}
	defer db.Close()
	tx, err := db.Begin()
	if err != nil {
		return state{}, err
	}
	defer tx.Rollback()
	return readSQL(tx)
}

func (q *SQLite) publish(old state, s ledger.Snapshot) error {
	m, err := describe(s)
	if err != nil {
		return err
	}
	db, err := q.open()
	if err != nil {
		return err
	}
	defer db.Close()
	tx, err := db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	if old.token == "" {
		if _, err = tx.Exec(schema); err != nil {
			return err
		}
		if _, err = tx.Exec("INSERT INTO manifest VALUES(1,?,?,?,?)", m.Format, m.Level, m.Version, m.SHA256); err != nil {
			return err
		}
	} else {
		// The first write obtains SQLite's writer lock and checks the token.
		res, err := tx.Exec("UPDATE manifest SET version=?,digest=? WHERE singleton=1 AND digest=? AND version=?",
			m.Version, m.SHA256, old.token, old.snapshot.Version())
		if err != nil {
			return err
		}
		n, err := res.RowsAffected()
		if err != nil {
			return err
		}
		if n != 1 {
			return errCAS
		}
	}
	for _, c := range s.History[old.snapshot.Version():] {
		if err = insertCommit(tx, c); err != nil {
			return err
		}
	}
	// Full read-back before publication is deliberate in this small experiment.
	if _, err = readSQL(tx); err != nil {
		return err
	}
	return tx.Commit()
}

func insertCommit(tx *sql.Tx, c ledger.Commit) error {
	n := c.Receipt.Version
	m := c.Request
	m.Sources, m.Records, m.Decisions = nil, nil, nil
	req, err := json.Marshal(m)
	if err != nil {
		return err
	}
	ack, err := json.Marshal(c.Receipt)
	if err != nil {
		return err
	}
	if _, err = tx.Exec("INSERT INTO operations VALUES(?,?,?,?)", n, m.ID, string(req), string(ack)); err != nil {
		return err
	}
	for _, src := range c.Request.Sources {
		raw := src.Bytes
		src.Bytes = nil
		meta, err := json.Marshal(src)
		if err != nil {
			return err
		}
		if _, err = tx.Exec("INSERT INTO sources VALUES(?,?,?,?,?)", src.Sequence, src.ID, n, string(meta), raw); err != nil {
			return err
		}
	}
	for i, r := range c.Request.Records {
		body := r.Body
		r.Body = ""
		meta, err := json.Marshal(r)
		if err != nil {
			return err
		}
		if _, err = tx.Exec("INSERT INTO record_versions VALUES(?,?,?,?,?,?)", r.ID, r.Revision, n, i, string(meta), body); err != nil {
			return err
		}
	}
	for i, d := range c.Request.Decisions {
		b, err := json.Marshal(d)
		if err != nil {
			return err
		}
		if _, err = tx.Exec("INSERT INTO decisions VALUES(?,?,?,?)", d.ID, n, i, string(b)); err != nil {
			return err
		}
	}
	return nil
}

func each(tx *sql.Tx, query string, fn func(*sql.Rows) error) error {
	rows, err := tx.Query(query)
	if err != nil {
		return err
	}
	defer rows.Close()
	for rows.Next() {
		if err = fn(rows); err != nil {
			return err
		}
	}
	return rows.Err()
}

func readSQL(tx *sql.Tx) (state, error) {
	var m manifest
	if err := tx.QueryRow("SELECT format,level,version,digest FROM manifest WHERE singleton=1").
		Scan(&m.Format, &m.Level, &m.Version, &m.SHA256); err != nil {
		return state{}, err
	}
	s := ledger.Snapshot{Format: m.Format, Level: m.Level}
	err := each(tx, "SELECT version,operation_id,request,receipt FROM operations ORDER BY version", func(row *sql.Rows) error {
		var n int
		var id string
		var req, ack []byte
		var c ledger.Commit
		if err := row.Scan(&n, &id, &req, &ack); err != nil {
			return err
		}
		if n != s.Version()+1 || ledger.Strict(req, &c.Request) != nil || ledger.Strict(ack, &c.Receipt) != nil || id != c.Request.ID {
			return corrupt("operations row")
		}
		if c.Request.Sources != nil || c.Request.Records != nil || c.Request.Decisions != nil {
			return corrupt("inlined database objects")
		}
		s.History = append(s.History, c)
		return nil
	})
	if err != nil {
		return state{}, err
	}
	err = each(tx, "SELECT version,seq,source_id,metadata,bytes FROM sources ORDER BY seq", func(row *sql.Rows) error {
		var n, seq int
		var id string
		var meta, raw []byte
		var src ledger.Source
		if err := row.Scan(&n, &seq, &id, &meta, &raw); err != nil {
			return err
		}
		if n < 1 || n > s.Version() || ledger.Strict(meta, &src) != nil || src.Sequence != seq || src.ID != id || src.Bytes != nil {
			return corrupt("sources row")
		}
		src.Bytes = raw
		req := &s.History[n-1].Request
		req.Sources = append(req.Sources, src)
		return nil
	})
	if err != nil {
		return state{}, err
	}
	err = each(tx, "SELECT version,ordinal,id,revision,metadata,body FROM record_versions ORDER BY version,ordinal", func(row *sql.Rows) error {
		var n, i, rev int
		var id, body string
		var meta []byte
		var r ledger.Record
		if err := row.Scan(&n, &i, &id, &rev, &meta, &body); err != nil {
			return err
		}
		if n < 1 || n > s.Version() || ledger.Strict(meta, &r) != nil || r.ID != id || r.Revision != rev || r.Body != "" {
			return corrupt("record row")
		}
		req := &s.History[n-1].Request
		if i != len(req.Records) {
			return corrupt("record ordinal")
		}
		r.Body = body
		req.Records = append(req.Records, r)
		return nil
	})
	if err != nil {
		return state{}, err
	}
	err = each(tx, "SELECT version,ordinal,id,document FROM decisions ORDER BY version,ordinal", func(row *sql.Rows) error {
		var n, i int
		var id string
		var data []byte
		var d ledger.Decision
		if err := row.Scan(&n, &i, &id, &data); err != nil {
			return err
		}
		if n < 1 || n > s.Version() || ledger.Strict(data, &d) != nil || id != d.ID {
			return corrupt("decision row")
		}
		req := &s.History[n-1].Request
		if i != len(req.Decisions) {
			return corrupt("decision ordinal")
		}
		req.Decisions = append(req.Decisions, d)
		return nil
	})
	if err != nil {
		return state{}, err
	}
	if err = check(m, s); err != nil {
		return state{}, err
	}
	return state{s, m.SHA256}, nil
}
