// Copyright (C) 2026 NereidAI
// SPDX-License-Identifier: Apache-2.0

// Package confirm issues confirmation tokens for physical writes and
// records an audit log. Emergency stop is deterministic and outside the LLM.
package confirm

import (
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"sync"
)

// Token is a one-time confirmation token.
type Token struct {
	ID string
}

// Manager issues and consumes confirmation tokens.
type Manager struct {
	mu      sync.Mutex
	pending map[string]bool
	audit   []string
}

// New creates a Manager.
func New() *Manager {
	return &Manager{pending: map[string]bool{}}
}

// Issue creates a confirmation token for a pending physical write.
func (m *Manager) Issue() string {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		panic(fmt.Sprintf("rand: %v", err))
	}
	id := hex.EncodeToString(b[:])
	m.mu.Lock()
	defer m.mu.Unlock()
	m.pending[id] = true
	return id
}

// Confirm consumes a token. Returns false if the token is unknown or already used.
func (m *Manager) Confirm(id string) bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	ok, exists := m.pending[id]
	if !exists || !ok {
		return false
	}
	delete(m.pending, id)
	return true
}

// Audit records an invocation decision.
func (m *Manager) Audit(entry string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.audit = append(m.audit, entry)
}

// AuditLog returns the audit entries.
func (m *Manager) AuditLog() []string {
	m.mu.Lock()
	defer m.mu.Unlock()
	out := make([]string, len(m.audit))
	copy(out, m.audit)
	return out
}
