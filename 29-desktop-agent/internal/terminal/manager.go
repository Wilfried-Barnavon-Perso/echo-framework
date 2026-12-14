// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package terminal

import (
	"errors"
	"fmt"
	"sync"
	"sync/atomic"

	"echo-desktop-agent/internal/config"
)

const (
	DefaultCols = 120
	DefaultRows = 32
	MinCols     = 20
	MaxCols     = 500
	MinRows     = 5
	MaxRows     = 200
)

type ptySession interface {
	Write(p []byte) error
	Resize(cols, rows int) error
	Close() error
}

type sessionFactory func(
	sid string,
	cols, rows int,
	onOutput func(sid string, data []byte),
	onExit func(sid string, exitCode int, reason string),
) (ptySession, error)

type managedSession struct {
	token uint64
	pty   ptySession
}

// ClampSize normalise les dimensions du terminal (défaut 120x32, bornes [20..500] x [5..200]).
func ClampSize(cols, rows int) (int, int) {
	if cols <= 0 {
		cols = DefaultCols
	}
	if rows <= 0 {
		rows = DefaultRows
	}
	if cols < MinCols {
		cols = MinCols
	} else if cols > MaxCols {
		cols = MaxCols
	}
	if rows < MinRows {
		rows = MinRows
	} else if rows > MaxRows {
		rows = MaxRows
	}
	return cols, rows
}

// Manager orchestre de façon thread-safe les sessions ConPTY actives (max TerminalMaxSessions).
type Manager struct {
	mu          sync.Mutex
	maxSessions int
	epoch       uint64
	nextToken   uint64
	pending     map[string]bool
	sessions    map[string]*managedSession
	onOutput    func(sessionID string, data []byte)
	onExit      func(sessionID string, exitCode int, reason string)
	openFn      sessionFactory
}

// NewManager crée un gestionnaire de terminaux borné à config.TerminalMaxSessions sessions.
func NewManager(onOutput func(sessionID string, data []byte), onExit func(sessionID string, exitCode int, reason string)) *Manager {
	return newManagerWithFactory(config.TerminalMaxSessions, onOutput, onExit, openPTYSession)
}

func newManagerWithFactory(
	maxSessions int,
	onOutput func(sessionID string, data []byte),
	onExit func(sessionID string, exitCode int, reason string),
	openFn sessionFactory,
) *Manager {
	if maxSessions <= 0 {
		maxSessions = config.TerminalMaxSessions
	}
	if openFn == nil {
		openFn = openPTYSession
	}
	return &Manager{
		maxSessions: maxSessions,
		pending:     make(map[string]bool),
		sessions:    make(map[string]*managedSession),
		onOutput:    onOutput,
		onExit:      onExit,
		openFn:      openFn,
	}
}

// Open démarre une nouvelle session terminal identifiée par sessionID.
func (m *Manager) Open(sessionID string, cols, rows int) error {
	if err := ValidateSessionID(sessionID); err != nil {
		return err
	}
	c, r := ClampSize(cols, rows)

	m.mu.Lock()
	if _, exists := m.sessions[sessionID]; exists || m.pending[sessionID] {
		m.mu.Unlock()
		return fmt.Errorf("terminal session already exists: %s", sessionID)
	}
	if len(m.sessions)+len(m.pending) >= m.maxSessions {
		m.mu.Unlock()
		return fmt.Errorf("maximum terminal sessions reached (%d)", m.maxSessions)
	}
	m.pending[sessionID] = true
	m.nextToken++
	token := m.nextToken
	startEpoch := m.epoch
	onOut := m.onOutput
	onEx := m.onExit
	openFn := m.openFn
	m.mu.Unlock()

	var exited atomic.Bool
	wrappedExit := func(sid string, exitCode int, reason string) {
		exited.Store(true)
		m.mu.Lock()
		if cur, ok := m.sessions[sid]; ok && cur.token == token {
			delete(m.sessions, sid)
		}
		m.mu.Unlock()
		if onEx != nil {
			onEx(sid, exitCode, reason)
		}
	}

	sess, err := openFn(sessionID, c, r, onOut, wrappedExit)

	m.mu.Lock()
	delete(m.pending, sessionID)
	if err != nil {
		m.mu.Unlock()
		return err
	}
	if m.epoch != startEpoch {
		m.mu.Unlock()
		_ = sess.Close()
		return errors.New("terminal session aborted during CloseAll")
	}
	if !exited.Load() {
		m.sessions[sessionID] = &managedSession{token: token, pty: sess}
	}
	m.mu.Unlock()
	return nil
}

// Write écrit des octets bruts vers l'entrée standard du terminal ciblé.
func (m *Manager) Write(sessionID string, data []byte) error {
	m.mu.Lock()
	entry, ok := m.sessions[sessionID]
	m.mu.Unlock()
	if !ok {
		return fmt.Errorf("unknown terminal session: %s", sessionID)
	}
	return entry.pty.Write(data)
}

// Resize ajuste les dimensions (cols x rows) d'une session active.
func (m *Manager) Resize(sessionID string, cols, rows int) error {
	m.mu.Lock()
	entry, ok := m.sessions[sessionID]
	m.mu.Unlock()
	if !ok {
		return fmt.Errorf("unknown terminal session: %s", sessionID)
	}
	return entry.pty.Resize(cols, rows)
}

// Close ferme et supprime la session terminal ciblée (idempotent).
func (m *Manager) Close(sessionID string) error {
	m.mu.Lock()
	entry, ok := m.sessions[sessionID]
	if ok {
		delete(m.sessions, sessionID)
	}
	m.mu.Unlock()
	if !ok {
		return nil
	}
	return entry.pty.Close()
}

// CloseAll ferme toutes les sessions actives et invalide les ouvertures en cours.
func (m *Manager) CloseAll() {
	m.mu.Lock()
	m.epoch++
	list := make([]ptySession, 0, len(m.sessions))
	for sid, entry := range m.sessions {
		list = append(list, entry.pty)
		delete(m.sessions, sid)
	}
	m.mu.Unlock()

	for _, s := range list {
		_ = s.Close()
	}
}

// Count retourne le nombre de sessions terminales actuellement actives.
func (m *Manager) Count() int {
	m.mu.Lock()
	defer m.mu.Unlock()
	return len(m.sessions)
}
