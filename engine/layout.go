package engine

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

const shardLayoutName = "SHARDING.json"

type shardLayout struct {
	Version int    `json:"version"`
	Shards  int    `json:"shards"`
	Routing string `json:"routing"`
}

const shardRouting = "fnv1a-collection-v1"

// validateSingleLayout prevents opening a sharded root as an empty single store.
// The caller holds the root directory lock, just like OpenSharded.
func validateSingleLayout(dir string) error {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return err
	}
	for _, e := range entries {
		if e.Name() == shardLayoutName || strings.HasPrefix(e.Name(), "shard-") {
			return errors.New("sharded directory must be opened with OpenSharded")
		}
	}
	return nil
}

// prepareShardLayout pins both shard count and routing algorithm on disk.
// Legacy directories are adopted only when their complete layout matches.
func prepareShardLayout(dir string, numShards int) error {
	var layout shardLayout
	err := readMetadata(filepath.Join(dir, shardLayoutName), &layout)
	legacy := errors.Is(err, os.ErrNotExist)
	if err != nil && !legacy {
		return err
	}
	if !legacy && (layout.Version != 1 || layout.Routing != shardRouting || layout.Shards != numShards) {
		return fmt.Errorf("shard layout mismatch: stored version=%d shards=%d routing=%q; requested shards=%d (resharding is not supported)", layout.Version, layout.Shards, layout.Routing, numShards)
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		return err
	}
	found := make(map[string]bool)
	for _, e := range entries {
		name := e.Name()
		if name == manifestName || name == "wal.log" {
			return errors.New("single-store directory cannot be opened as a sharded store")
		}
		if _, ok := runFileID(name); ok {
			return errors.New("single-store SSTables found in sharded root")
		}
		if strings.HasPrefix(name, "shard-") {
			if !e.IsDir() {
				return fmt.Errorf("invalid shard directory: %s", name)
			}
			found[name] = true
		}
	}
	if !legacy || len(found) > 0 {
		if len(found) != numShards {
			return fmt.Errorf("incomplete or mismatched shard layout: found %d directories, requested %d", len(found), numShards)
		}
		for i := 0; i < numShards; i++ {
			if !found[fmt.Sprintf("shard-%02d", i)] {
				return fmt.Errorf("missing shard directory: shard-%02d", i)
			}
		}
	}
	if legacy {
		for i := 0; i < numShards; i++ {
			if err := os.MkdirAll(filepath.Join(dir, fmt.Sprintf("shard-%02d", i)), 0o700); err != nil {
				return err
			}
		}
		return writeMetadata(filepath.Join(dir, shardLayoutName), shardLayout{1, numShards, shardRouting})
	}
	return nil
}
