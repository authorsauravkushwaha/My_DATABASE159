//go:build !windows

package engine

import (
	"errors"
	"testing"
)

func TestShardedRootLockSerializesLayoutAccess(t *testing.T) {
	dir := t.TempDir()
	ss, err := OpenSharded(dir, 2, Options{})
	if err != nil {
		t.Fatal(err)
	}
	for _, count := range []int{2, 4} {
		if other, err := OpenSharded(dir, count, Options{}); !errors.Is(err, errStoreLocked) {
			if other != nil {
				other.Close()
			}
			t.Fatalf("expected exclusive root lock, got %v", err)
		}
	}
	if other, err := Open(dir); !errors.Is(err, errStoreLocked) {
		if other != nil {
			other.Close()
		}
		t.Fatalf("single opener bypassed sharded root lock: %v", err)
	}
	if err := ss.Close(); err != nil {
		t.Fatal(err)
	}
	if err := ss.Close(); err != nil {
		t.Fatal("close is not idempotent:", err)
	}
	ss, err = OpenSharded(dir, 2, Options{})
	if err != nil {
		t.Fatal("root lock retained after close:", err)
	}
	defer ss.Close()
}
