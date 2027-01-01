// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { get, writable } from 'svelte/store';

export enum Shortcut {
	// Workspace tabs (10 configurable — no OPEN_COMMENTS in ECHO V7)
	QUICK_OPEN = 'quickOpen',
	OPEN_FILES = 'openFiles',
	OPEN_DESKTOP = 'openDesktop',
	NEW_FILE = 'newFile',
	NEW_TERMINAL = 'newTerminal',
	NEW_BROWSER = 'newBrowser',
	CLOSE_TAB = 'closeTab',
	NEXT_TAB = 'nextTab',
	PREVIOUS_TAB = 'prevTab',
	TOGGLE_SPLIT = 'toggleSplit',

	// Chat (7 configurable)
	NEW_CHAT = 'newChat',
	NEW_TEMPORARY_CHAT = 'newTemporaryChat',
	DELETE_CHAT = 'deleteChat',
	OPEN_MODEL_SELECTOR = 'openModelSelector',
	TOGGLE_DICTATION = 'toggleDictation',
	NAVIGATE_CHAT_UP = 'navigateChatUp',
	NAVIGATE_CHAT_DOWN = 'navigateChatDown',

	// Global (6 configurable)
	SEARCH = 'search',
	OPEN_SETTINGS = 'openSettings',
	SHOW_SHORTCUTS = 'showShortcuts',
	TOGGLE_SIDEBAR = 'toggleSidebar',
	TOGGLE_CONTROLS = 'toggleControls',
	CLOSE_MODAL = 'closeModal',

	// Input (2 configurable + 5 contextual)
	FOCUS_INPUT = 'focusInput',
	CLEAR_INPUT_SELECTIONS = 'clearInputSelections',
	ACCEPT_AUTOCOMPLETE = 'acceptAutocomplete',
	PREVENT_FILE_CREATION = 'preventFileCreation',
	ATTACH_FILE = 'attachFile',
	ADD_PROMPT = 'addPrompt',
	TALK_TO_MODEL = 'talkToModel',

	// Message (6 configurable + 2 contextual)
	GENERATE_MESSAGE_PAIR = 'generateMessagePair',
	REGENERATE_RESPONSE = 'regenerateResponse',
	ALLOW_TOOL_CALL = 'allowToolCall',
	DENY_TOOL_CALL = 'denyToolCall',
	COPY_LAST_CODE_BLOCK = 'copyLastCodeBlock',
	COPY_LAST_RESPONSE = 'copyLastResponse',
	NAVIGATE_PROMPT_HISTORY_UP = 'navigatePromptHistoryUp',
	STOP_GENERATING = 'stopGenerating',

	// Voice (1 contextual)
	TOGGLE_MUTE = 'toggleMute'
}

export const CONFIGURABLE_SHORTCUTS = [
	Shortcut.QUICK_OPEN,
	Shortcut.OPEN_FILES,
	Shortcut.OPEN_DESKTOP,
	Shortcut.NEW_FILE,
	Shortcut.NEW_TERMINAL,
	Shortcut.NEW_BROWSER,
	Shortcut.CLOSE_TAB,
	Shortcut.NEXT_TAB,
	Shortcut.PREVIOUS_TAB,
	Shortcut.TOGGLE_SPLIT,
	Shortcut.NEW_CHAT,
	Shortcut.NEW_TEMPORARY_CHAT,
	Shortcut.DELETE_CHAT,
	Shortcut.OPEN_MODEL_SELECTOR,
	Shortcut.TOGGLE_DICTATION,
	Shortcut.NAVIGATE_CHAT_UP,
	Shortcut.NAVIGATE_CHAT_DOWN,
	Shortcut.SEARCH,
	Shortcut.OPEN_SETTINGS,
	Shortcut.SHOW_SHORTCUTS,
	Shortcut.TOGGLE_SIDEBAR,
	Shortcut.TOGGLE_CONTROLS,
	Shortcut.CLOSE_MODAL,
	Shortcut.FOCUS_INPUT,
	Shortcut.CLEAR_INPUT_SELECTIONS,
	Shortcut.GENERATE_MESSAGE_PAIR,
	Shortcut.REGENERATE_RESPONSE,
	Shortcut.ALLOW_TOOL_CALL,
	Shortcut.DENY_TOOL_CALL,
	Shortcut.COPY_LAST_CODE_BLOCK,
	Shortcut.COPY_LAST_RESPONSE
] as const;

export const CONTEXTUAL_SHORTCUTS = [
	Shortcut.ACCEPT_AUTOCOMPLETE,
	Shortcut.PREVENT_FILE_CREATION,
	Shortcut.ATTACH_FILE,
	Shortcut.ADD_PROMPT,
	Shortcut.TALK_TO_MODEL,
	Shortcut.NAVIGATE_PROMPT_HISTORY_UP,
	Shortcut.STOP_GENERATING,
	Shortcut.TOGGLE_MUTE
] as const;

export type ConfigurableShortcut = (typeof CONFIGURABLE_SHORTCUTS)[number];
export type ContextualShortcut = (typeof CONTEXTUAL_SHORTCUTS)[number];
export type KeybindingsMap = Record<ConfigurableShortcut, string>;

export interface ShortcutDefinition {
	id: Shortcut;
	labelKey: string;
	keys: string[];
	category: 'Tabs' | 'Chat' | 'Global' | 'Input' | 'Message' | 'Voice';
	configurable: boolean;
	tooltipKey?: string;
}

export const DEFAULT_KEYBINDINGS: KeybindingsMap = {
	[Shortcut.QUICK_OPEN]: 'Cmd+P',
	[Shortcut.OPEN_FILES]: 'Cmd+Shift+E',
	[Shortcut.OPEN_DESKTOP]: 'Cmd+Alt+D',
	[Shortcut.NEW_FILE]: 'Cmd+Alt+N',
	[Shortcut.NEW_TERMINAL]: 'Ctrl+`',
	[Shortcut.NEW_BROWSER]: 'Cmd+Shift+B',
	[Shortcut.CLOSE_TAB]: 'Cmd+W',
	[Shortcut.NEXT_TAB]: 'Cmd+Shift+]',
	[Shortcut.PREVIOUS_TAB]: 'Cmd+Shift+[',
	[Shortcut.TOGGLE_SPLIT]: 'Cmd+\\',
	[Shortcut.NEW_CHAT]: 'Cmd+Shift+O',
	[Shortcut.NEW_TEMPORARY_CHAT]: "Cmd+Shift+'",
	[Shortcut.DELETE_CHAT]: 'Cmd+Shift+Backspace',
	[Shortcut.OPEN_MODEL_SELECTOR]: 'Cmd+Shift+M',
	[Shortcut.TOGGLE_DICTATION]: 'Cmd+Shift+L',
	[Shortcut.NAVIGATE_CHAT_UP]: '',
	[Shortcut.NAVIGATE_CHAT_DOWN]: '',
	[Shortcut.SEARCH]: 'Cmd+K',
	[Shortcut.OPEN_SETTINGS]: 'Cmd+.',
	[Shortcut.SHOW_SHORTCUTS]: 'Cmd+/',
	[Shortcut.TOGGLE_SIDEBAR]: 'Cmd+Shift+S',
	[Shortcut.TOGGLE_CONTROLS]: '',
	[Shortcut.CLOSE_MODAL]: 'Escape',
	[Shortcut.FOCUS_INPUT]: 'Shift+Escape',
	[Shortcut.CLEAR_INPUT_SELECTIONS]: 'Escape',
	[Shortcut.GENERATE_MESSAGE_PAIR]: 'Cmd+Shift+Enter',
	[Shortcut.REGENERATE_RESPONSE]: 'Cmd+R',
	[Shortcut.ALLOW_TOOL_CALL]: 'Cmd+Alt+Enter',
	[Shortcut.DENY_TOOL_CALL]: 'Cmd+Alt+Backspace',
	[Shortcut.COPY_LAST_CODE_BLOCK]: 'Cmd+Shift+;',
	[Shortcut.COPY_LAST_RESPONSE]: 'Cmd+Shift+C'
};

export const SHORTCUT_DEFINITIONS: Record<Shortcut, ShortcutDefinition> = {
	[Shortcut.QUICK_OPEN]: { id: Shortcut.QUICK_OPEN, labelKey: 'echo.shell.shortcuts.quick_open', keys: ['mod', 'P'], category: 'Tabs', configurable: true },
	[Shortcut.OPEN_FILES]: { id: Shortcut.OPEN_FILES, labelKey: 'echo.shell.shortcuts.open_files', keys: ['mod', 'shift', 'E'], category: 'Tabs', configurable: true },
	[Shortcut.OPEN_DESKTOP]: { id: Shortcut.OPEN_DESKTOP, labelKey: 'echo.shell.shortcuts.open_desktop', keys: ['mod', 'alt', 'D'], category: 'Tabs', configurable: true },
	[Shortcut.NEW_FILE]: { id: Shortcut.NEW_FILE, labelKey: 'echo.shell.shortcuts.new_file', keys: ['mod', 'alt', 'N'], category: 'Tabs', configurable: true },
	[Shortcut.NEW_TERMINAL]: { id: Shortcut.NEW_TERMINAL, labelKey: 'echo.shell.shortcuts.new_terminal', keys: ['ctrl', '`'], category: 'Tabs', configurable: true },
	[Shortcut.NEW_BROWSER]: { id: Shortcut.NEW_BROWSER, labelKey: 'echo.shell.shortcuts.new_browser', keys: ['mod', 'shift', 'B'], category: 'Tabs', configurable: true },
	[Shortcut.CLOSE_TAB]: { id: Shortcut.CLOSE_TAB, labelKey: 'echo.shell.shortcuts.close_tab', keys: ['mod', 'W'], category: 'Tabs', configurable: true },
	[Shortcut.NEXT_TAB]: { id: Shortcut.NEXT_TAB, labelKey: 'echo.shell.shortcuts.next_tab', keys: ['mod', 'shift', ']'], category: 'Tabs', configurable: true },
	[Shortcut.PREVIOUS_TAB]: { id: Shortcut.PREVIOUS_TAB, labelKey: 'echo.shell.shortcuts.previous_tab', keys: ['mod', 'shift', '['], category: 'Tabs', configurable: true },
	[Shortcut.TOGGLE_SPLIT]: { id: Shortcut.TOGGLE_SPLIT, labelKey: 'echo.shell.shortcuts.toggle_split', keys: ['mod', '\\'], category: 'Tabs', configurable: true },
	[Shortcut.NEW_CHAT]: { id: Shortcut.NEW_CHAT, labelKey: 'echo.shell.shortcuts.new_chat', keys: ['mod', 'shift', 'O'], category: 'Chat', configurable: true },
	[Shortcut.NEW_TEMPORARY_CHAT]: { id: Shortcut.NEW_TEMPORARY_CHAT, labelKey: 'echo.shell.shortcuts.new_temporary_chat', keys: ['mod', 'shift', "'"], category: 'Chat', configurable: true },
	[Shortcut.DELETE_CHAT]: { id: Shortcut.DELETE_CHAT, labelKey: 'echo.shell.shortcuts.delete_chat', keys: ['mod', 'shift', 'Backspace'], category: 'Chat', configurable: true },
	[Shortcut.OPEN_MODEL_SELECTOR]: { id: Shortcut.OPEN_MODEL_SELECTOR, labelKey: 'echo.shell.shortcuts.open_model_selector', keys: ['mod', 'shift', 'M'], category: 'Chat', configurable: true },
	[Shortcut.TOGGLE_DICTATION]: { id: Shortcut.TOGGLE_DICTATION, labelKey: 'echo.shell.shortcuts.toggle_dictation', keys: ['mod', 'shift', 'L'], category: 'Chat', configurable: true },
	[Shortcut.NAVIGATE_CHAT_UP]: { id: Shortcut.NAVIGATE_CHAT_UP, labelKey: 'echo.shell.shortcuts.navigate_chat_up', keys: [], category: 'Chat', configurable: true },
	[Shortcut.NAVIGATE_CHAT_DOWN]: { id: Shortcut.NAVIGATE_CHAT_DOWN, labelKey: 'echo.shell.shortcuts.navigate_chat_down', keys: [], category: 'Chat', configurable: true },
	[Shortcut.SEARCH]: { id: Shortcut.SEARCH, labelKey: 'echo.shell.shortcuts.search', keys: ['mod', 'K'], category: 'Global', configurable: true },
	[Shortcut.OPEN_SETTINGS]: { id: Shortcut.OPEN_SETTINGS, labelKey: 'echo.shell.shortcuts.open_settings', keys: ['mod', '.'], category: 'Global', configurable: true },
	[Shortcut.SHOW_SHORTCUTS]: { id: Shortcut.SHOW_SHORTCUTS, labelKey: 'echo.shell.shortcuts.show_shortcuts', keys: ['mod', '/'], category: 'Global', configurable: true },
	[Shortcut.TOGGLE_SIDEBAR]: { id: Shortcut.TOGGLE_SIDEBAR, labelKey: 'echo.shell.shortcuts.toggle_sidebar', keys: ['mod', 'shift', 'S'], category: 'Global', configurable: true },
	[Shortcut.TOGGLE_CONTROLS]: { id: Shortcut.TOGGLE_CONTROLS, labelKey: 'echo.shell.shortcuts.toggle_controls', keys: [], category: 'Global', configurable: true },
	[Shortcut.CLOSE_MODAL]: { id: Shortcut.CLOSE_MODAL, labelKey: 'echo.shell.shortcuts.close_modal', keys: ['Escape'], category: 'Global', configurable: true },
	[Shortcut.FOCUS_INPUT]: { id: Shortcut.FOCUS_INPUT, labelKey: 'echo.shell.shortcuts.focus_input', keys: ['shift', 'Escape'], category: 'Input', configurable: true },
	[Shortcut.CLEAR_INPUT_SELECTIONS]: { id: Shortcut.CLEAR_INPUT_SELECTIONS, labelKey: 'echo.shell.shortcuts.clear_input_selections', keys: ['Escape'], category: 'Input', configurable: true },
	[Shortcut.ACCEPT_AUTOCOMPLETE]: { id: Shortcut.ACCEPT_AUTOCOMPLETE, labelKey: 'echo.shell.shortcuts.accept_autocomplete', keys: ['Tab'], category: 'Input', configurable: false },
	[Shortcut.PREVENT_FILE_CREATION]: { id: Shortcut.PREVENT_FILE_CREATION, labelKey: 'echo.shell.shortcuts.prevent_file_creation', keys: ['mod', 'shift', 'V'], category: 'Input', configurable: false },
	[Shortcut.ATTACH_FILE]: { id: Shortcut.ATTACH_FILE, labelKey: 'echo.shell.shortcuts.attach_file', keys: ['#'], category: 'Input', configurable: false },
	[Shortcut.ADD_PROMPT]: { id: Shortcut.ADD_PROMPT, labelKey: 'echo.shell.shortcuts.add_prompt', keys: ['/'], category: 'Input', configurable: false },
	[Shortcut.TALK_TO_MODEL]: { id: Shortcut.TALK_TO_MODEL, labelKey: 'echo.shell.shortcuts.talk_to_model', keys: ['@'], category: 'Input', configurable: false },
	[Shortcut.GENERATE_MESSAGE_PAIR]: { id: Shortcut.GENERATE_MESSAGE_PAIR, labelKey: 'echo.shell.shortcuts.generate_message_pair', keys: ['mod', 'shift', 'Enter'], category: 'Message', configurable: true },
	[Shortcut.REGENERATE_RESPONSE]: { id: Shortcut.REGENERATE_RESPONSE, labelKey: 'echo.shell.shortcuts.regenerate_response', keys: ['mod', 'R'], category: 'Message', configurable: true },
	[Shortcut.ALLOW_TOOL_CALL]: { id: Shortcut.ALLOW_TOOL_CALL, labelKey: 'echo.shell.shortcuts.allow_tool_call', keys: ['mod', 'alt', 'Enter'], category: 'Message', configurable: true },
	[Shortcut.DENY_TOOL_CALL]: { id: Shortcut.DENY_TOOL_CALL, labelKey: 'echo.shell.shortcuts.deny_tool_call', keys: ['mod', 'alt', 'Backspace'], category: 'Message', configurable: true },
	[Shortcut.COPY_LAST_CODE_BLOCK]: { id: Shortcut.COPY_LAST_CODE_BLOCK, labelKey: 'echo.shell.shortcuts.copy_last_code_block', keys: ['mod', 'shift', ';'], category: 'Message', configurable: true },
	[Shortcut.COPY_LAST_RESPONSE]: { id: Shortcut.COPY_LAST_RESPONSE, labelKey: 'echo.shell.shortcuts.copy_last_response', keys: ['mod', 'shift', 'C'], category: 'Message', configurable: true },
	[Shortcut.NAVIGATE_PROMPT_HISTORY_UP]: { id: Shortcut.NAVIGATE_PROMPT_HISTORY_UP, labelKey: 'echo.shell.shortcuts.navigate_prompt_history_up', keys: ['ArrowUp'], category: 'Message', configurable: false },
	[Shortcut.STOP_GENERATING]: { id: Shortcut.STOP_GENERATING, labelKey: 'echo.shell.shortcuts.stop_generating', keys: ['Escape'], category: 'Message', configurable: false },
	[Shortcut.TOGGLE_MUTE]: { id: Shortcut.TOGGLE_MUTE, labelKey: 'echo.shell.shortcuts.toggle_mute', keys: ['M'], category: 'Voice', configurable: false }
};

export const keybindings = writable<KeybindingsMap>({ ...DEFAULT_KEYBINDINGS });

const STORAGE_KEY = 'echo.keybindings.v7';

const isMacPlatform = (): boolean =>
	typeof navigator !== 'undefined' && /Mac|iPhone|iPad/i.test(navigator.userAgent);

export function isConfigurableShortcut(id: Shortcut): id is ConfigurableShortcut {
	return (CONFIGURABLE_SHORTCUTS as readonly Shortcut[]).includes(id);
}

export function loadKeybindings(saved?: Partial<Record<string, string>>): KeybindingsMap {
	let source: Partial<Record<string, string>> | undefined = saved;
	if (!source && typeof localStorage !== 'undefined' && typeof localStorage.getItem === 'function') {
		try {
			const raw = localStorage.getItem(STORAGE_KEY);
			if (raw) source = JSON.parse(raw) as Partial<Record<string, string>>;
		} catch {
			source = undefined;
		}
	}
	const updated: KeybindingsMap = { ...DEFAULT_KEYBINDINGS };
	if (source && typeof source === 'object') {
		for (const id of CONFIGURABLE_SHORTCUTS) {
			if (typeof source[id] === 'string') {
				updated[id] = source[id] as string;
			}
		}
	}
	keybindings.set(updated);
	return updated;
}

export function saveKeybindings(next: Partial<KeybindingsMap>): KeybindingsMap {
	const merged: KeybindingsMap = { ...get(keybindings) };
	for (const id of CONFIGURABLE_SHORTCUTS) {
		if (typeof next[id] === 'string') {
			merged[id] = next[id] as string;
		}
	}
	keybindings.set(merged);
	if (typeof localStorage !== 'undefined' && typeof localStorage.setItem === 'function') {
		try {
			localStorage.setItem(STORAGE_KEY, JSON.stringify(merged));
		} catch {
			// Ignorer le quota localStorage plein.
		}
	}
	return merged;
}

export function resetKeybindings(): void {
	keybindings.set({ ...DEFAULT_KEYBINDINGS });
	if (typeof localStorage !== 'undefined' && typeof localStorage.removeItem === 'function') {
		localStorage.removeItem(STORAGE_KEY);
	}
}

export function eventToChord(
	event: Pick<KeyboardEvent, 'key' | 'code' | 'metaKey' | 'ctrlKey' | 'altKey' | 'shiftKey' | 'isComposing'>,
	mac = isMacPlatform()
): string {
	if (!event.key) return '';
	if (['Meta', 'Control', 'Alt', 'Shift'].includes(event.key)) return '';

	const parts: string[] = [];
	if (mac) {
		if (event.metaKey) parts.push('Cmd');
		if (event.ctrlKey) parts.push('Ctrl');
	} else if (event.ctrlKey) {
		parts.push('Cmd');
	}
	if (event.altKey) parts.push('Alt');
	if (event.shiftKey) parts.push('Shift');

	let key = event.key;
	if (mac && event.altKey && /^Key[A-Z]$/.test(event.code) && !/^[a-z]$/i.test(key)) {
		key = event.code.slice(3);
	}
	if (key === ' ') key = 'Space';
	if (key.length === 1) key = key.toUpperCase();
	if (key === '"') key = "'";
	if (key === ':') key = ';';
	if (key === '?') key = '/';
	if (key === '{') key = '[';
	if (key === '}') key = ']';

	parts.push(key);
	return parts.join('+');
}

export function formatShortcutKeys(keys: string[] | string, mac = isMacPlatform()): string[] {
	const tokens = Array.isArray(keys) ? keys : keys ? keys.split('+') : [];
	return tokens.map((raw) => {
		const token = raw.toLowerCase();
		if (token === 'mod' || token === 'cmd') return mac ? '⌘' : 'Ctrl';
		if (token === 'ctrl') return mac ? '⌃' : 'Ctrl';
		if (token === 'alt') return mac ? '⌥' : 'Alt';
		if (token === 'shift') return mac ? '⇧' : 'Shift';
		if (token === 'escape' || token === 'esc') return 'Esc';
		if (token === 'backspace') return mac ? '⌫' : 'Backspace';
		if (token === 'enter') return mac ? '↩' : 'Enter';
		if (token === 'tab') return mac ? '⇥' : 'Tab';
		if (token === 'arrowup') return '↑';
		return raw.length === 1 ? raw.toUpperCase() : raw;
	});
}

export function formatChord(chord: string, mac = isMacPlatform()): string {
	const formatted = formatShortcutKeys(chord, mac);
	return mac ? formatted.join('') : formatted.join('+');
}

export function matchesShortcut(
	event: Pick<KeyboardEvent, 'key' | 'code' | 'metaKey' | 'ctrlKey' | 'altKey' | 'shiftKey' | 'isComposing'>,
	shortcut: Shortcut,
	options: { bindings?: KeybindingsMap; mac?: boolean } = {}
): boolean {
	if (event.isComposing) return false;
	const mac = options.mac ?? isMacPlatform();
	const chord = eventToChord(event, mac);
	if (!chord) return false;

	if (isConfigurableShortcut(shortcut)) {
		const map = options.bindings ?? get(keybindings);
		const expected = map[shortcut];
		if (!expected) return false;
		const normalizedExpected = mac ? expected : expected.replace(/^Ctrl\+/, 'Cmd+');
		return chord === normalizedExpected;
	}

	const def = SHORTCUT_DEFINITIONS[shortcut];
	if (!def?.keys.length) return false;
	const expected = def.keys
		.map((k) => {
			const lower = k.toLowerCase();
			if (lower === 'mod') return 'Cmd';
			if (lower === 'ctrl') return mac ? 'Ctrl' : 'Cmd';
			if (lower === 'alt') return 'Alt';
			if (lower === 'shift') return 'Shift';
			return k.length === 1 ? k.toUpperCase() : k;
		})
		.join('+');
	return chord === expected;
}

export function matchKeybinding(
	event: Pick<KeyboardEvent, 'key' | 'code' | 'metaKey' | 'ctrlKey' | 'altKey' | 'shiftKey' | 'isComposing'>,
	bindings: KeybindingsMap = get(keybindings),
	mac = isMacPlatform()
): ConfigurableShortcut | null {
	if (event.isComposing) return null;
	const chord = eventToChord(event, mac);
	if (!chord) return null;
	for (const id of CONFIGURABLE_SHORTCUTS) {
		const expected = bindings[id];
		if (!expected) continue;
		const normalized = mac ? expected : expected.replace(/^Ctrl\+/, 'Cmd+');
		if (normalized === chord) return id;
	}
	return null;
}
