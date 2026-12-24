package engine

import (
	"os"
	"path/filepath"
	"testing"
)

func TestShardLayoutRejectsCountChangesAndPreservesData(t *testing.T) {
	dir := t.TempDir()
	ss, err := OpenSharded(dir, 4, Options{})
	if err != nil {
		t.Fatal(err)
	}
	if err := ss.Set([]byte("p:project:c:users:r:1"), []byte("safe")); err != nil {
		t.Fatal(err)
	}
	if err := ss.Close(); err != nil {
		t.Fatal(err)
	}
	for _, count := range []int{1, 2, 8} {
		if opened, err := OpenSharded(dir, count, Options{}); err == nil {
			opened.Close()
			t.Fatalf("accepted unsafe shard count %d", count)
		}
	}
	ss, err = OpenSharded(dir, 4, Options{})
	if err != nil {
		t.Fatal(err)
	}
	defer ss.Close()
	value, ok, err := ss.Get("p:project:c:users:r:1")
	if err != nil || !ok || string(value) != "safe" {
		t.Fatalf("lost data after rejected layout change: %q %v %v", value, ok, err)
	}
}

func TestShardLayoutCannotBeOpenedAsSingleStoreOrViceVersa(t *testing.T) {
	t.Run("sharded-as-single", func(t *testing.T) {
		dir := t.TempDir()
		ss, err := OpenSharded(dir, 2, Options{})
		if err != nil {
			t.Fatal(err)
		}
		if err := ss.Close(); err != nil {
			t.Fatal(err)
		}
		if s, err := Open(dir); err == nil {
			s.Close()
			t.Fatal("opened sharded root as single store")
		}
	})
	t.Run("single-as-sharded", func(t *testing.T) {
		dir := t.TempDir()
		s, err := Open(dir)
		if err != nil {
			t.Fatal(err)
		}
		mustSet(t, s, "x", "safe")
		if err := s.Close(); err != nil {
			t.Fatal(err)
		}
		if ss, err := OpenSharded(dir, 2, Options{}); err == nil {
			ss.Close()
			t.Fatal("opened single store as sharded root")
		}
		s, err = Open(dir)
		if err != nil {
			t.Fatal(err)
		}
		defer s.Close()
		assertValue(t, s, "x", "safe")
	})
}

func TestShardLayoutLegacyAdoption(t *testing.T) {
	dir := t.TempDir()
	ss, err := OpenSharded(dir, 4, Options{})
	if err != nil {
		t.Fatal(err)
	}
	if err := ss.Set([]byte("x"), []byte("legacy")); err != nil {
		t.Fatal(err)
	}
	if err := ss.Close(); err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(filepath.Join(dir, shardLayoutName)); err != nil {
		t.Fatal(err)
	}
	if ss, err := OpenSharded(dir, 2, Options{}); err == nil {
		ss.Close()
		t.Fatal("adopted legacy directory with wrong shard count")
	}
	ss, err = OpenSharded(dir, 4, Options{})
	if err != nil {
		t.Fatal(err)
	}
	defer ss.Close()
	value, ok, err := ss.Get("x")
	if err != nil || !ok || string(value) != "legacy" {
		t.Fatalf("legacy data lost: %q %v %v", value, ok, err)
	}
	var layout shardLayout
	if err := readMetadata(filepath.Join(dir, shardLayoutName), &layout); err != nil {
		t.Fatal(err)
	}
	if layout.Shards != 4 || layout.Routing != shardRouting {
		t.Fatalf("incorrect adopted layout: %+v", layout)
	}
}

func TestShardLayoutFailsClosedOnCorruptionOrMissingShard(t *testing.T) {
	for _, kind := range []string{"corrupt", "missing", "version", "routing", "unexpected-directory"} {
		t.Run(kind, func(t *testing.T) {
			dir := t.TempDir()
			ss, err := OpenSharded(dir, 2, Options{})
			if err != nil {
				t.Fatal(err)
			}
			if err := ss.Close(); err != nil {
				t.Fatal(err)
			}
			switch kind {
			case "corrupt":
				mustWrite(t, filepath.Join(dir, shardLayoutName), []byte("corrupt"))
			case "missing":
				if err := os.RemoveAll(filepath.Join(dir, "shard-01")); err != nil {
					t.Fatal(err)
				}
			case "unexpected-directory":
				if err := os.Mkdir(filepath.Join(dir, "shard-02"), 0o700); err != nil {
					t.Fatal(err)
				}
			default:
				layout := shardLayout{1, 2, shardRouting}
				if kind == "version" {
					layout.Version = 99
				} else {
					layout.Routing = "unknown"
				}
				if err := writeMetadata(filepath.Join(dir, shardLayoutName), layout); err != nil {
					t.Fatal(err)
				}
			}
			if ss, err := OpenSharded(dir, 2, Options{}); err == nil {
				ss.Close()
				t.Fatal("accepted invalid shard layout")
			}
			lock, err := acquireDirLock(dir)
			if err != nil {
				t.Fatal("failed open retained root lock:", err)
			}
			defer lock.release()
		})
	}
}

func TestShardRoutingV1Compatibility(t *testing.T) {
	// Golden routes protect existing directories from accidental changes to
	// bloomHash or collection-prefix extraction under the same layout version.
	ss := &ShardedStore{shards: make([]*LSMStore, 64)}
	for key, want := range map[string]int{
		"x":                      5,
		"record-123":             30,
		"p:project:c:users:r:1":  22,
		"p:project:c:users:r:2":  22,
		"p:project:c:events:r:1": 27,
		"p:other:c:users:r:1":    33,
	} {
		route, _ := routingPrefix(key)
		if got := ss.shardIndex(route); got != want {
			t.Fatalf("%s routing changed for %q: got %d, want %d; existing data requires a migration", shardRouting, key, got, want)
		}
	}
}
