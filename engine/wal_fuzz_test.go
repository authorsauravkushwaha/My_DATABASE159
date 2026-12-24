package engine

import (
	"encoding/binary"
	"testing"
)

// FuzzDecodeBinaryBatch exercises length/count/op parsing with arbitrary
// attacker- or disk-controlled bytes. The decoder must return an error rather
// than panic, allocate excessively, or accept trailing data.
func FuzzDecodeBinaryBatch(f *testing.F) {
	f.Add([]byte{walBatchMagic, 0, 0, 0, 0})
	f.Add([]byte{walBatchMagic, 0, 0, 0, 1, walSetOp, 0, 1, 0, 0, 0, 1, 'k', 'v'})
	f.Fuzz(func(t *testing.T, payload []byte) {
		if len(payload) > maxWALFrame {
			t.Skip()
		}
		_, _ = decodeBinaryBatch(payload)
	})
}

// This regression fixture verifies that a delete entry cannot smuggle a value
// payload, which otherwise creates inconsistent framing and recovery behavior.
func TestDecodeBinaryBatchRejectsDeleteValue(t *testing.T) {
	payload := make([]byte, 5+7+2)
	payload[0] = walBatchMagic
	binary.BigEndian.PutUint32(payload[1:5], 1)
	payload[5] = walDelOp
	binary.BigEndian.PutUint16(payload[6:8], 1)
	binary.BigEndian.PutUint32(payload[8:12], 1)
	payload[12] = 'k'
	payload[13] = 'v'
	if _, err := decodeBinaryBatch(payload); err == nil {
		t.Fatal("accepted delete entry with value bytes")
	}
}
