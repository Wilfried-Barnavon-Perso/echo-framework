// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

//go:build windows

package input

import "testing"

func TestIsIntegrityBlocked(t *testing.T) {
	const (
		lowRID    uint32 = 0x1000
		mediumRID uint32 = 0x2000
		highRID   uint32 = 0x3000
		systemRID uint32 = 0x4000
	)

	cases := []struct {
		name      string
		targetRID uint32
		selfRID   uint32
		want      bool
	}{
		{"self_zero_safe", highRID, 0, false},
		{"equal_medium", mediumRID, mediumRID, false},
		{"equal_high", highRID, highRID, false},
		{"lower_target", lowRID, mediumRID, false},
		{"medium_to_high", highRID, mediumRID, true},
		{"medium_to_system", systemRID, mediumRID, true},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if got := isIntegrityBlocked(tc.targetRID, tc.selfRID); got != tc.want {
				t.Fatalf("isIntegrityBlocked(%#x, %#x) = %v, want %v", tc.targetRID, tc.selfRID, got, tc.want)
			}
		})
	}
}

func TestCheckWindowUIPIZero(t *testing.T) {
	if err := checkWindowUIPI(0); err != nil {
		t.Fatalf("checkWindowUIPI(0) = %v, want nil", err)
	}
}

func TestGetSelfIntegrityRID(t *testing.T) {
	rid, ok := getSelfIntegrityRID()
	if !ok {
		t.Fatalf("getSelfIntegrityRID() returned ok=false")
	}
	if rid == 0 {
		t.Fatalf("getSelfIntegrityRID() returned rid=0")
	}
}
