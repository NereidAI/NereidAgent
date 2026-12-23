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

// Pending is a physical write awaiting confirmation.
type Pending struct {
	Device  string
	Command string
	Value   any
}

// Manager issues and consumes confirmation tokens.
type Manager struct {
	mu      sync.Mutex
	pending map[string]Pending
	audit   []string
}

// New creates a Manager.
func New() *Manager {
	return &Manager{pending: map[string]Pending{}}
}

// Issue creates a confirmation token for a pending physical write.
func (m *Manager) Issue() string {
	return m.issue(Pending{})
}

// IssueFor creates a confirmation token for a pending write.
func (m *Manager) IssueFor(device, command string, value any) string {
	return m.issue(Pending{Device: device, Command: command, Value: value})
}

func (m *Manager) issue(p Pending) string {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		panic(fmt.Sprintf("rand: %v", err))
	}
	id := hex.EncodeToString(b[:])
	m.mu.Lock()
	defer m.mu.Unlock()
	m.pending[id] = p
	return id
}

// PendingWrite returns the pending write for a token.
func (m *Manager) PendingWrite(id string) (Pending, bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	p, ok := m.pending[id]
	return p, ok
}

// Confirm consumes a token. Returns the pending write and true if valid.
func (m *Manager) Confirm(id string) (Pending, bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	p, ok := m.pending[id]
	if !ok {
		return Pending{}, false
	}
	delete(m.pending, id)
	return p, true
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
