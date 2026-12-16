package storage

import (
	"archive/tar"
	"bytes"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"

	"memorystrata/internal/ledger"
)

const published = "refs/heads/published"

// Git is a dedicated, local bare repository. Only published is authoritative.
type Git struct{ Dir string }

func NewGit(dir string, s ledger.Snapshot) (*Git, error) {
	if err := s.Validate(); err != nil {
		return nil, err
	}
	abs, err := filepath.Abs(dir)
	if err != nil {
		return nil, err
	}
	// Do not restore on top of existing, possibly newer data.
	if err = os.Mkdir(abs, 0700); err != nil {
		return nil, err
	}
	g := &Git{abs}
	if _, err = g.run("", "", "init", "--quiet", "--bare", "--initial-branch=published", "--template=", abs); err != nil {
		return nil, err
	}
	if err = g.publish(state{}, s); err != nil {
		return nil, err
	}
	return g, nil
}

func (g *Git) run(work, index string, args ...string) ([]byte, error) {
	cfg := []string{
		"-c", "core.autocrlf=false", "-c", "core.hooksPath=" + os.DevNull,
		"-c", "core.attributesFile=" + os.DevNull, "-c", "commit.gpgsign=false",
		"-c", "user.name=MemoryStrata", "-c", "user.email=synthetic@example.invalid",
	}
	abs, err := filepath.Abs(g.Dir)
	if err != nil {
		return nil, err
	}
	if args[0] != "init" {
		cfg = append(cfg, "--git-dir="+abs)
	}
	if work != "" {
		cfg = append(cfg, "--work-tree="+work)
	}
	cmd := exec.Command("git", append(cfg, args...)...)
	cmd.Dir = work
	// Ignore the developer's index, worktree, hooks, attributes and identity.
	cmd.Env = []string{"GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=" + os.DevNull, "GIT_ATTR_NOSYSTEM=1", "GIT_NO_REPLACE_OBJECTS=1"}
	for _, key := range []string{"PATH", "SYSTEMROOT", "TMP", "TEMP", "TMPDIR"} {
		if value, ok := os.LookupEnv(key); ok {
			cmd.Env = append(cmd.Env, key+"="+value)
		}
	}
	if index != "" {
		cmd.Env = append(cmd.Env, "GIT_INDEX_FILE="+index)
	}
	out, err := cmd.Output()
	if err != nil {
		return nil, fmt.Errorf("git %s: %w", args[0], err)
	}
	return out, nil
}

func (g *Git) head() (string, error) {
	out, err := g.run("", "", "rev-parse", "--verify", published)
	return strings.TrimSpace(string(out)), err
}

func (g *Git) load() (state, error) {
	oid, err := g.head()
	if err != nil {
		return state{}, err
	}
	s, err := g.read(oid)
	if err != nil {
		return state{}, err
	}
	return state{s, oid}, nil
}

func (g *Git) read(oid string) (ledger.Snapshot, error) {
	var zero ledger.Snapshot
	archive, err := g.run("", "", "archive", "--format=tar", oid+"^{tree}")
	if err != nil {
		return zero, err
	}
	tr := tar.NewReader(bytes.NewReader(archive))
	files := map[string][]byte{}
	for {
		h, err := tr.Next()
		if err == io.EOF {
			break
		}
		if err != nil {
			return zero, err
		}
		if h.Typeflag == tar.TypeDir {
			continue
		}
		if h.Typeflag != tar.TypeReg {
			return zero, corrupt("unexpected tree entry")
		}
		if _, exists := files[h.Name]; exists {
			return zero, corrupt("duplicate tree entry")
		}
		b, err := io.ReadAll(tr)
		if err != nil {
			return zero, err
		}
		files[h.Name] = b
	}
	return parseTree(files)
}

// Build an isolated index and verify the *actual* assembled tree before CAS.
// A crash before update-ref cannot make a partial tree visible.
func (g *Git) stage(parent string, s ledger.Snapshot) (string, error) {
	files, err := render(s)
	if err != nil {
		return "", err
	}
	parentDir, err := filepath.Abs(filepath.Dir(g.Dir))
	if err != nil {
		return "", err
	}
	tmp, err := os.MkdirTemp(parentDir, ".memorystrata-stage-")
	if err != nil {
		return "", err
	}
	defer os.RemoveAll(tmp)
	work := filepath.Join(tmp, "tree")
	index := filepath.Join(tmp, "index")
	for name, data := range files {
		if !filepath.IsLocal(name) {
			return "", corrupt("non-local tree path")
		}
		target := filepath.Join(work, filepath.FromSlash(name))
		if err := os.MkdirAll(filepath.Dir(target), 0700); err != nil {
			return "", err
		}
		if err := os.WriteFile(target, data, 0600); err != nil {
			return "", err
		}
	}
	if _, err = g.run(work, index, "add", "--force", "--all", "--", "."); err != nil {
		return "", err
	}
	tree, err := g.run(work, index, "write-tree")
	if err != nil {
		return "", err
	}
	argv := []string{"commit-tree", strings.TrimSpace(string(tree)), "-m", fmt.Sprintf("Publish snapshot %d", s.Version())}
	if parent != "" {
		argv = append(argv, "-p", parent)
	}
	commit, err := g.run("", "", argv...)
	if err != nil {
		return "", err
	}
	oid := strings.TrimSpace(string(commit))
	if _, err = g.read(oid); err != nil {
		return "", err
	}
	return oid, nil
}

func (g *Git) publish(previous state, s ledger.Snapshot) error {
	oid, err := g.stage(previous.token, s)
	if err != nil {
		return err
	}
	_, err = g.run("", "", "update-ref", published, oid, previous.token)
	if err != nil {
		if head, e := g.head(); e == nil && head != previous.token {
			return errCAS
		}
	}
	return err
}
