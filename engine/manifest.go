package engine

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"sync/atomic"
)

const manifestName = "MANIFEST.json"

// The manifest is the sole authority for live SSTables. New files become live
// together at one atomic rename; directory enumeration is only for legacy import.
type runManifest struct {
	Version int      `json:"version"`
	NextID  uint64   `json:"next_id"`
	Runs    []string `json:"runs"` // newest first
}

type metadataEnvelope struct {
	Payload json.RawMessage `json:"payload"`
	SHA256  string          `json:"sha256"`
}

func readMetadata(path string, value any) error {
	data, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	var envelope metadataEnvelope
	if err := json.Unmarshal(data, &envelope); err != nil {
		return fmt.Errorf("invalid metadata %s: %w", path, err)
	}
	digest := sha256.Sum256(envelope.Payload)
	if envelope.SHA256 != hex.EncodeToString(digest[:]) {
		return fmt.Errorf("metadata checksum mismatch: %s", path)
	}
	if err := json.Unmarshal(envelope.Payload, value); err != nil {
		return fmt.Errorf("invalid metadata payload %s: %w", path, err)
	}
	return nil
}

// writeMetadata syncs file contents before publishing and the directory after.
// On ANY error callers must preserve both old and new files: a failed final
// directory sync can leave the outcome of rename uncertain until recovery.
func writeMetadata(path string, value any) error {
	payload, err := json.Marshal(value)
	if err != nil {
		return err
	}
	digest := sha256.Sum256(payload)
	data, err := json.Marshal(metadataEnvelope{payload, hex.EncodeToString(digest[:])})
	if err != nil {
		return err
	}
	tmp := path + ".tmp"
	f, err := os.OpenFile(tmp, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	defer os.Remove(tmp)
	if _, err := f.Write(data); err != nil {
		_ = f.Close()
		return err
	}
	if err := f.Sync(); err != nil {
		_ = f.Close()
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	if err := os.Rename(tmp, path); err != nil {
		return err
	}
	return syncDir(filepath.Dir(path))
}

func runFileID(name string) (uint64, bool) {
	if len(name) != 24 || name[:4] != "sst-" || name[20:] != ".sst" {
		return 0, false
	}
	id, err := strconv.ParseUint(name[4:20], 10, 64)
	return id, err == nil && name == fmt.Sprintf("sst-%016d.sst", id)
}

func persistRuns(dir string, runs []*SSTable, nextID uint64) error {
	names := make([]string, 0, len(runs))
	for _, run := range runs {
		names = append(names, filepath.Base(run.path))
	}
	return writeMetadata(filepath.Join(dir, manifestName), runManifest{1, nextID, names})
}

// readRunManifest accepts main's original unwrapped live-set format solely as
// an upgrade path. Envelope-like metadata must pass checksum validation; it
// must never be reinterpreted as a legacy directory listing on corruption.
func readRunManifest(path string, diskNextID uint64) (runManifest, bool, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return runManifest{}, false, err
	}
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(data, &fields); err != nil {
		return runManifest{}, false, err
	}
	_, hasPayload := fields["payload"]
	_, hasChecksum := fields["sha256"]
	if hasPayload || hasChecksum {
		var manifest runManifest
		err := readMetadata(path, &manifest)
		return manifest, false, err
	}
	var old struct {
		Version int      `json:"version"`
		Runs    []string `json:"runs"`
	}
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&old); err != nil {
		return runManifest{}, false, err
	}
	if decoder.Decode(new(any)) != io.EOF || old.Version != 1 || old.Runs == nil {
		return runManifest{}, false, errors.New("invalid legacy SSTable manifest")
	}
	// The original loader determined recency by filename, not list order.
	sort.Sort(sort.Reverse(sort.StringSlice(old.Runs)))
	return runManifest{Version: 1, NextID: diskNextID, Runs: old.Runs}, true, nil
}

func loadRuns(dir string, cache *blockCache, bloomChecks, bloomSkips *atomic.Uint64) ([]*SSTable, uint64, error) {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil, 0, err
	}
	var diskNames []string
	var diskNextID uint64
	for _, entry := range entries {
		if id, ok := runFileID(entry.Name()); ok && !entry.IsDir() {
			diskNames = append(diskNames, entry.Name())
			if id >= diskNextID {
				diskNextID = id + 1
			}
		}
	}
	manifest, upgradeManifest, err := readRunManifest(filepath.Join(dir, manifestName), diskNextID)
	legacy := errors.Is(err, os.ErrNotExist)
	if err != nil && !legacy {
		return nil, 0, err // Never guess the live set when metadata is corrupt.
	}
	if legacy {
		sort.Sort(sort.Reverse(sort.StringSlice(diskNames)))
		manifest = runManifest{1, diskNextID, diskNames}
	}
	if manifest.Version != 1 {
		return nil, 0, fmt.Errorf("unsupported manifest version: %d", manifest.Version)
	}
	live := make(map[string]bool, len(manifest.Runs))
	runs := make([]*SSTable, 0, len(manifest.Runs))
	for _, name := range manifest.Runs {
		id, ok := runFileID(name)
		if !ok || live[name] || id >= manifest.NextID {
			return nil, 0, fmt.Errorf("invalid manifest run: %q", name)
		}
		live[name] = true
		run, err := openSSTableWithCache(filepath.Join(dir, name), cache, bloomChecks, bloomSkips)
		if err != nil {
			return nil, 0, fmt.Errorf("open manifest run %s: %w", name, err)
		}
		runs = append(runs, run)
	}
	if legacy || upgradeManifest {
		if err := persistRuns(dir, runs, manifest.NextID); err != nil {
			return nil, 0, err
		}
	}
	// Orphans are unpublished outputs or superseded inputs. Their removal is
	// best effort; they must never participate in reads, even if removal fails.
	for _, name := range diskNames {
		if !live[name] {
			_ = os.Remove(filepath.Join(dir, name))
		}
	}
	if diskNextID > manifest.NextID {
		manifest.NextID = diskNextID
	}
	return runs, manifest.NextID, nil
}

func (s *LSMStore) installRunsLocked(runs []*SSTable) error {
	if err := persistRuns(s.dir, runs, s.nextID); err != nil {
		s.recoveryErr = fmt.Errorf("manifest publication failed; close and reopen store: %w", err)
		return s.recoveryErr
	}
	s.runs = runs
	if err := s.wal.Truncate(); err != nil {
		s.recoveryErr = fmt.Errorf("WAL checkpoint failed; close and reopen store: %w", err)
		return s.recoveryErr
	}
	s.mem.Reset()
	return nil
}
