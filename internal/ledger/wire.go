package ledger

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"strings"
	"unicode/utf8"
)

func invalid(reason string) error { return fmt.Errorf("%w: %s", ErrInvalid, reason) }

// Strict rejects ambiguous objects, trailing content and unsupported fields.
// Unknown annotations belong in record.extensions; a new semantic schema must
// not be silently down-converted. Duplicate keys inside extensions are invalid.
func Strict(b []byte, dst any) error {
	if !utf8.Valid(b) {
		return invalid("not UTF-8")
	}
	d := json.NewDecoder(bytes.NewReader(b))
	d.UseNumber()
	if err := unique(d); err != nil {
		return err
	}
	if _, err := d.Token(); err != io.EOF {
		return invalid("trailing JSON")
	}
	d = json.NewDecoder(bytes.NewReader(b))
	d.UseNumber()
	d.DisallowUnknownFields()
	if err := d.Decode(dst); err != nil {
		return invalid("unrecognized JSON shape")
	}
	return nil
}

func unique(d *json.Decoder) error {
	tok, err := d.Token()
	if err != nil {
		return invalid("bad JSON")
	}
	delim, ok := tok.(json.Delim)
	if !ok {
		return nil
	}
	seen := map[string]bool{}
	for d.More() {
		if delim == '{' {
			key, err := d.Token()
			name, ok := key.(string)
			// Go's default decoder matches field names without regard to
			// case. Reject aliases such as "value" plus "VALUE" as well.
			name = strings.ToLower(name)
			if err != nil || !ok || seen[name] {
				return invalid("bad or duplicate JSON key")
			}
			seen[name] = true
		}
		if err := unique(d); err != nil {
			return err
		}
	}
	if _, err := d.Token(); err != nil {
		return invalid("unfinished JSON")
	}
	return nil
}

type envelope struct {
	Snapshot Snapshot `json:"snapshot"`
	Digest   string   `json:"sha256"`
}

// Export is a canonical transfer package. It is not a dual-write channel.
// Hashes detect errors; they do not authenticate the sender.
func Export(s Snapshot) ([]byte, error) {
	if err := s.Validate(); err != nil {
		return nil, err
	}
	encoded, err := json.Marshal(s)
	if err != nil {
		return nil, err
	}
	return json.Marshal(envelope{s, SHA(encoded)})
}

func Import(b []byte) (Snapshot, error) {
	var e envelope
	if err := Strict(b, &e); err != nil {
		return Snapshot{}, err
	}
	encoded, err := json.Marshal(e.Snapshot)
	if err != nil || SHA(encoded) != e.Digest {
		return Snapshot{}, invalid("manifest digest")
	}
	if err = e.Snapshot.Validate(); err != nil {
		return Snapshot{}, err
	}
	return e.Snapshot, nil
}
