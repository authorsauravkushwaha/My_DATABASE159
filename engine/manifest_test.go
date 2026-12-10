package engine

import (
	"os"
	"path/filepath"
	"testing"
)

// Simulate a crash after the manifest switch but before stale SSTable cleanup:
// restore an old run containing a deleted key. Recovery must honor the
// manifest and ignore that orphan rather than resurrecting the key.
func TestManifestPreventsTombstoneResurrectionFromOrphanRun(t *testing.T) {
	dir := t.TempDir()
	s, err := OpenWithOptions(dir, Options{MemTableBytes: 1})
	if err != nil {
		t.Fatal(err)
	}
	if err := s.Set([]byte("deleted-key"), []byte("old value")); err != nil {
		t.Fatal(err)
	}
	var oldName string
	var oldBytes []byte
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	for _, entry := range entries {
		if isSSTableName(entry.Name()) {
			oldName = entry.Name()
			oldBytes, err = os.ReadFile(filepath.Join(dir, oldName))
			if err != nil {
				t.Fatal(err)
			}
			break
		}
	}
	if oldName == "" {
		t.Fatal("expected automatic flush to create an SSTable")
	}
	if err := s.Delete([]byte("deleted-key")); err != nil {
		t.Fatal(err)
	}
	if err := s.Compact(); err != nil {
		t.Fatal(err)
	}
	if err := s.Close(); err != nil {
		t.Fatal(err)
	}

	// Represents an old SSTable that survived or reappeared during an
	// interrupted cleanup. It is not listed in the committed manifest.
	if err := os.WriteFile(filepath.Join(dir, oldName), oldBytes, 0o600); err != nil {
		t.Fatal(err)
	}
	recovered, err := Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer recovered.Close()
	if value, found, err := recovered.Get("deleted-key"); err != nil || found {
		t.Fatalf("orphan stale run resurrected deleted key: value=%q found=%v err=%v", value, found, err)
	}
}

func TestManifestRejectsMissingLiveRun(t *testing.T) {
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, manifestFileName), []byte(`{"version":1,"runs":["sst-0000000000000001.sst"]}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := Open(dir); err == nil {
		t.Fatal("opened store with manifest pointing to a missing live SSTable")
	}
}
