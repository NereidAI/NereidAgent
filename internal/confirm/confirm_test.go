// Copyright (C) 2026 NereidAI
// SPDX-License-Identifier: Apache-2.0

package confirm

import "testing"

func TestTokenOneTime(t *testing.T) {
	m := New()
	id := m.Issue()
	if _, ok := m.Confirm(id); !ok {
		t.Fatal("first confirm should succeed")
	}
	if _, ok := m.Confirm(id); ok {
		t.Fatal("second confirm should fail")
	}
	m.Audit("write ok")
	if len(m.AuditLog()) != 1 {
		t.Fatal("audit log should have 1 entry")
	}
}
