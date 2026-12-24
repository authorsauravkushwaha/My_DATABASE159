package engine

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func mustSet(t *testing.T, s *LSMStore, key, value string) {
	t.Helper()
	if err := s.Set([]byte(key), []byte(value)); err != nil {
		t.Fatal(err)
	}
}

func mustRead(t *testing.T, path string) []byte {
	t.Helper()
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return data
}

func mustWrite(t *testing.T, path string, data []byte) {
	t.Helper()
	if err := os.WriteFile(path, data, 0o600); err != nil {
		t.Fatal(err)
	}
}

func assertValue(t *testing.T, s *LSMStore, key, want string) {
	t.Helper()
	value, ok, err := s.Get(key)
	if err != nil || !ok || string(value) != want {
		t.Fatalf("%s: got %q, %v, %v; want %q", key, value, ok, err, want)
	}
}

// Reconstruct on-disk crash boundaries, including compaction outputs alongside
// retired inputs. In particular a dropped tombstone must never resurrect data.
func TestManifestCompactionCrashBoundaries(t *testing.T) {
	for _, stage := range []string{"before-publication", "after-publication", "after-checkpoint", "partial-cleanup"} {
		t.Run(stage, func(t *testing.T) {
			dir := t.TempDir()
			s, err := OpenWithOptions(dir, Options{MaxSSTableBytes: 1})
			if err != nil {
				t.Fatal(err)
			}
			mustSet(t, s, "deleted", "never-resurrect")
			mustSet(t, s, "updated", "old")
			if err := s.flushLocked(); err != nil {
				t.Fatal(err)
			}
			mustSet(t, s, "stable", "keep")
			if err := s.flushLocked(); err != nil {
				t.Fatal(err)
			}
			oldManifest := mustRead(t, filepath.Join(dir, manifestName))
			oldRuns := make(map[string][]byte)
			for _, run := range s.runs {
				oldRuns[run.path] = mustRead(t, run.path)
			}
			if err := s.Delete([]byte("deleted")); err != nil {
				t.Fatal(err)
			}
			mustSet(t, s, "updated", "new")
			mustSet(t, s, "inserted", "fresh")
			wal := mustRead(t, filepath.Join(dir, "wal.log"))
			if err := s.Compact(); err != nil {
				t.Fatal(err)
			}
			if len(s.runs) != 3 {
				t.Fatalf("expected split output, got %d runs", len(s.runs))
			}
			if err := s.Close(); err != nil {
				t.Fatal(err)
			}
			for path, data := range oldRuns {
				mustWrite(t, path, data)
			}
			switch stage {
			case "before-publication":
				mustWrite(t, filepath.Join(dir, manifestName), oldManifest)
				mustWrite(t, filepath.Join(dir, "wal.log"), wal)
			case "after-publication":
				mustWrite(t, filepath.Join(dir, "wal.log"), wal)
			case "partial-cleanup":
				for path := range oldRuns {
					if err := os.Remove(path); err != nil {
						t.Fatal(err)
					}
					break
				}
			}
			recovered, err := Open(dir)
			if err != nil {
				t.Fatal(err)
			}
			defer recovered.Close()
			assertValue(t, recovered, "updated", "new")
			assertValue(t, recovered, "stable", "keep")
			assertValue(t, recovered, "inserted", "fresh")
			if _, ok, err := recovered.Get("deleted"); ok || !errors.Is(err, errNotFound) {
				t.Fatalf("deleted record resurrected: ok=%v err=%v", ok, err)
			}
			rows, err := recovered.Scan("", 0)
			if err != nil || len(rows) != 3 {
				t.Fatalf("scan after recovery: %v %v", rows, err)
			}
		})
	}
}

func TestManifestEmptyCompactionDoesNotResurrect(t *testing.T) {
	dir := t.TempDir()
	s, err := Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	mustSet(t, s, "deleted", "old")
	if err := s.flushLocked(); err != nil {
		t.Fatal(err)
	}
	path := s.runs[0].path
	old := mustRead(t, path)
	if err := s.Delete([]byte("deleted")); err != nil {
		t.Fatal(err)
	}
	if err := s.Compact(); err != nil {
		t.Fatal(err)
	}
	if len(s.runs) != 0 {
		t.Fatal("expected empty live set")
	}
	if err := s.Close(); err != nil {
		t.Fatal(err)
	}
	mustWrite(t, path, old) // crash before retiring the obsolete input
	s, err = Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	if _, ok, err := s.Get("deleted"); ok || !errors.Is(err, errNotFound) {
		t.Fatalf("empty manifest ignored: %v %v", ok, err)
	}
	mustSet(t, s, "new", "value")
	if err := s.flushLocked(); err != nil {
		t.Fatal(err)
	}
	if s.runs[0].path == path {
		t.Fatal("reused a retired SSTable ID")
	}
}

func TestManifestRejectsInvalidMetadataAndMissingRuns(t *testing.T) {
	for _, kind := range []string{"checksum", "version", "duplicate", "path-traversal", "next-id", "missing-run"} {
		t.Run(kind, func(t *testing.T) {
			dir := t.TempDir()
			s, err := Open(dir)
			if err != nil {
				t.Fatal(err)
			}
			mustSet(t, s, "x", "safe")
			if err := s.Close(); err != nil {
				t.Fatal(err)
			}
			path := filepath.Join(dir, manifestName)
			var manifest runManifest
			if err := readMetadata(path, &manifest); err != nil {
				t.Fatal(err)
			}
			switch kind {
			case "checksum":
				data := strings.Replace(string(mustRead(t, path)), `"version":1`, `"version":2`, 1)
				mustWrite(t, path, []byte(data))
			case "missing-run":
				if err := os.Remove(filepath.Join(dir, manifest.Runs[0])); err != nil {
					t.Fatal(err)
				}
			default:
				switch kind {
				case "version":
					manifest.Version = 99
				case "duplicate":
					manifest.Runs = append(manifest.Runs, manifest.Runs[0])
				case "path-traversal":
					manifest.Runs[0] = "../" + manifest.Runs[0]
				case "next-id":
					manifest.NextID = 0
				}
				if err := writeMetadata(path, manifest); err != nil {
					t.Fatal(err)
				}
			}
			if recovered, err := Open(dir); err == nil {
				recovered.Close()
				t.Fatal("accepted invalid manifest state")
			}
			// Failed open must release the lock and must not rewrite metadata.
			lock, err := acquireDirLock(dir)
			if err != nil {
				t.Fatal(err)
			}
			defer lock.release()
		})
	}
}

func TestManifestLegacyAdoptionAndUnpublishedOrphans(t *testing.T) {
	dir := t.TempDir()
	s, err := OpenWithOptions(dir, Options{MemTableBytes: 1})
	if err != nil {
		t.Fatal(err)
	}
	mustSet(t, s, "x", "old")
	mustSet(t, s, "x", "new")
	if err := s.Close(); err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(filepath.Join(dir, manifestName)); err != nil {
		t.Fatal(err)
	}
	s, err = Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	assertValue(t, s, "x", "new")
	if _, err := os.Stat(filepath.Join(dir, manifestName)); err != nil {
		t.Fatal("legacy adoption did not persist manifest:", err)
	}
	if err := s.Close(); err != nil {
		t.Fatal(err)
	}
	orphan := filepath.Join(dir, fmt.Sprintf("sst-%016d.sst", 999))
	mustWrite(t, orphan, []byte("unpublished/corrupt output must not be opened"))
	mustWrite(t, filepath.Join(dir, "interrupted.tmp"), []byte("partial"))
	s, err = Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	assertValue(t, s, "x", "new")
	if s.nextID < 1000 {
		t.Fatal("did not reserve orphan IDs")
	}
	for _, path := range []string{orphan, filepath.Join(dir, "interrupted.tmp")} {
		if _, err := os.Stat(path); !errors.Is(err, os.ErrNotExist) {
			t.Fatalf("orphan not cleaned up: %s (%v)", path, err)
		}
	}
}

func TestManifestPublicationFailureRequiresRecovery(t *testing.T) {
	dir := t.TempDir()
	s, err := Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	mustSet(t, s, "x", "safe-in-wal")
	// Block metadata temp creation after the SSTable has been made durable.
	if err := os.Mkdir(filepath.Join(dir, manifestName+".tmp"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := s.flushLocked(); err == nil {
		t.Fatal("expected publication failure")
	}
	assertValue(t, s, "x", "safe-in-wal")
	if err := s.Set([]byte("y"), []byte("blocked")); err == nil {
		t.Fatal("accepted write after uncertain publication")
	}
	if err := s.Delete([]byte("x")); err == nil {
		t.Fatal("accepted delete after uncertain publication")
	}
	if err := s.WriteBatch([]BatchOp{{Key: "y", Value: "blocked"}}); err == nil {
		t.Fatal("accepted batch after uncertain publication")
	}
	if err := s.Compact(); err == nil {
		t.Fatal("accepted compaction after uncertain publication")
	}
	if err := s.Close(); err == nil {
		t.Fatal("close hid recovery-required state")
	}
	s, err = Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	assertValue(t, s, "x", "safe-in-wal")
	mustSet(t, s, "y", "works-after-recovery")
}

func TestManifestCheckpointFailureRequiresRecovery(t *testing.T) {
	dir := t.TempDir()
	s, err := Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	mustSet(t, s, "x", "durable")
	// Force Truncate to fail after successful manifest publication, without
	// releasing the store lock or removing the existing WAL contents.
	if err := s.wal.file.Close(); err != nil {
		t.Fatal(err)
	}
	if err := s.flushLocked(); err == nil {
		t.Fatal("expected checkpoint failure")
	}
	if err := s.Set([]byte("y"), []byte("blocked")); err == nil {
		t.Fatal("accepted mutation after checkpoint failure")
	}
	assertValue(t, s, "x", "durable")
	if err := s.Close(); err == nil {
		t.Fatal("close hid checkpoint failure")
	}
	s, err = Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	assertValue(t, s, "x", "durable")
	mustSet(t, s, "y", "recovered")
}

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
		if _, valid := runFileID(entry.Name()); valid {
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
	if value, found, err := recovered.Get("deleted-key"); !errors.Is(err, errNotFound) || found {
		t.Fatalf("orphan stale run resurrected deleted key: value=%q found=%v err=%v", value, found, err)
	}
}

func TestManifestRejectsMissingLiveRun(t *testing.T) {
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, manifestName), []byte(`{"version":1,"runs":["sst-0000000000000001.sst"]}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := Open(dir); err == nil {
		t.Fatal("opened store with manifest pointing to a missing live SSTable")
	}
}

// Main already wrote unwrapped manifests before this branch introduced the
// checksummed envelope. Upgrade the committed set, never all files on disk.
func TestUpgradeMainManifestPreservesLiveSet(t *testing.T) {
	for _, empty := range []bool{false, true} {
		t.Run(fmt.Sprintf("empty=%v", empty), func(t *testing.T) {
			dir := t.TempDir()
			s, err := Open(dir)
			if err != nil {
				t.Fatal(err)
			}
			mustSet(t, s, "deleted", "stale")
			if err := s.flushLocked(); err != nil {
				t.Fatal(err)
			}
			stalePath := s.runs[0].path
			stale := mustRead(t, stalePath)
			if err := s.Delete([]byte("deleted")); err != nil {
				t.Fatal(err)
			}
			if !empty {
				mustSet(t, s, "live", "keep")
			}
			if err := s.Compact(); err != nil {
				t.Fatal(err)
			}
			names := make([]string, 0, len(s.runs))
			for _, run := range s.runs {
				names = append(names, filepath.Base(run.path))
			}
			if err := s.Close(); err != nil {
				t.Fatal(err)
			}
			raw, err := json.Marshal(struct {
				Version int      `json:"version"`
				Runs    []string `json:"runs"`
			}{1, names})
			if err != nil {
				t.Fatal(err)
			}
			mustWrite(t, filepath.Join(dir, manifestName), raw)
			mustWrite(t, stalePath, stale)
			s, err = Open(dir)
			if err != nil {
				t.Fatal(err)
			}
			defer s.Close()
			if _, found, err := s.Get("deleted"); found || !errors.Is(err, errNotFound) {
				t.Fatalf("resurrected deleted data: %v %v", found, err)
			}
			if !empty {
				assertValue(t, s, "live", "keep")
			}
			var manifest runManifest
			if err := readMetadata(filepath.Join(dir, manifestName), &manifest); err != nil {
				t.Fatal("not upgraded to checksummed format:", err)
			}
			mustSet(t, s, "new", "after upgrade")
		})
	}
}
