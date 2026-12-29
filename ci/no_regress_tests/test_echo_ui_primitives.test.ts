// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
import { afterEach, describe, expect, it, vi } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import type { ComponentType, SvelteComponent } from 'svelte';

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const UI_DIR = path.join(REPO_ROOT, '16-docker-echo-webui', 'src', 'lib', 'components', 'echo', 'ui');

vi.mock('$lib/constants', () => ({
	WEBUI_BASE_URL: ''
}));

vi.mock('$lib/i18n', () => ({
	default: {
		subscribe: (fn: (val: { t: (k: string) => string }) => void) => {
			fn({ t: (k: string) => k });
			return () => {};
		}
	}
}));

import {
	computeFloatingPosition,
	echoPortal,
	getEchoBodyScrollLockCount,
	getEchoEscapeStackDepth,
	lockEchoBodyScroll,
	registerEchoEscapeLayer
} from '$lib/utils/echo/portal';
import { getOutputText, type OutputItem } from '$lib/utils/echo/structuredOutput';
import {
	echoHostComponents,
	getEchoHostComponents,
	registerEchoHostComponents
} from '$lib/stores/echo/hostComponents';
import { buildSideChatOutputItems, type UiSideChatMessage } from '$lib/apis/echo/side_chat';

describe('getOutputText', () => {
	it('returns empty string for null, undefined, non-array or empty array', () => {
		expect(getOutputText(null)).toBe('');
		expect(getOutputText(undefined)).toBe('');
		expect(getOutputText('hello')).toBe('');
		expect(getOutputText({})).toBe('');
		expect(getOutputText([])).toBe('');
	});

	it('extracts text from single and multiple message blocks and ignores non-message items', () => {
		const items: OutputItem[] = [
			{
				type: 'reasoning',
				id: 'r1',
				status: 'completed',
				summary: [{ type: 'summary_text', text: 'internal thought' }]
			},
			{
				type: 'function_call',
				id: 'fc1',
				call_id: 'c1',
				name: 'read_file',
				arguments: { path: 'a.txt' },
				status: 'completed'
			},
			{
				type: 'message',
				id: 'm1',
				role: 'assistant',
				content: [
					{ type: 'output_text', text: 'Hello ' },
					{ type: 'output_text', text: 'world' }
				]
			},
			{
				type: 'message',
				id: 'm2',
				role: 'assistant',
				content: [{ type: 'output_text', text: 'Second paragraph' }]
			}
		];

		expect(getOutputText(items)).toBe('Hello world\n\nSecond paragraph');
	});

	it('is compatible with buildSideChatOutputItems', () => {
		const msg: UiSideChatMessage = {
			step_index: 1,
			role: 'assistant',
			text: 'Synthesized answer',
			thinking: 'Thinking step',
			tools: [{ name: 'search', args: { q: 'echo' } }],
			updated_at: 1700000000
		};
		const items = buildSideChatOutputItems(msg, 'side-1');
		expect(getOutputText(items)).toBe('Synthesized answer');
	});
});

describe('echoHostComponents DIP registry', () => {
	const resetRegistry = () => {
		echoHostComponents.set({
			Markdown: null,
			Messages: null,
			NativeDesktop: null,
			AutomationModal: null,
			RichTextInput: null
		});
	};

	afterEach(resetRegistry);

	it('starts with null for all 5 slots', () => {
		expect(getEchoHostComponents()).toEqual({
			Markdown: null,
			Messages: null,
			NativeDesktop: null,
			AutomationModal: null,
			RichTextInput: null
		});
	});

	it('supports non-destructive partial registration and notifies subscribers', () => {
		const fakeMarkdown = (() => {}) as unknown as ComponentType<SvelteComponent<any>>;
		const fakeMessages = (() => {}) as unknown as ComponentType<SvelteComponent<any>>;
		const fakeDesktop = (() => {}) as unknown as ComponentType<SvelteComponent<any>>;
		const fakeModal = (() => {}) as unknown as ComponentType<SvelteComponent<any>>;

		const snapshots: Array<ReturnType<typeof getEchoHostComponents>> = [];
		const unsub = echoHostComponents.subscribe((val) => snapshots.push(val));

		registerEchoHostComponents({ Markdown: fakeMarkdown });
		expect(getEchoHostComponents()).toEqual({
			Markdown: fakeMarkdown,
			Messages: null,
			NativeDesktop: null,
			AutomationModal: null,
			RichTextInput: null
		});

		registerEchoHostComponents({ Messages: fakeMessages });
		expect(getEchoHostComponents().Markdown).toBe(fakeMarkdown);
		expect(getEchoHostComponents().Messages).toBe(fakeMessages);

		registerEchoHostComponents({ NativeDesktop: fakeDesktop, AutomationModal: fakeModal });
		expect(getEchoHostComponents()).toEqual({
			Markdown: fakeMarkdown,
			Messages: fakeMessages,
			NativeDesktop: fakeDesktop,
			AutomationModal: fakeModal,
			RichTextInput: null
		});
		expect(snapshots.length).toBeGreaterThanOrEqual(4);

		unsub();
	});
});

describe('echo/ui primitives boundary static check', () => {
	it('all files under src/lib/components/echo/ui carry Apache-2.0 SPDX and zero host component imports', () => {
		const files = fs.readdirSync(UI_DIR).filter((f) => f.endsWith('.svelte') || f.endsWith('.ts'));

		expect(files.length).toBe(14);
		for (const file of files) {
			const src = fs.readFileSync(path.join(UI_DIR, file), 'utf-8');
			expect(src, `${file} missing Apache-2.0 SPDX`).toContain('SPDX-License-Identifier: Apache-2.0');
			expect(src, `${file} imports host component`).not.toMatch(/\$lib\/components\/(?!echo\/)/);
		}
	});
});

function createMinimalDomEnv() {
	type Listener = { fn: (ev: any) => void; capture: boolean };
	const listeners = new Map<string, Listener[]>();

	const makeNode = (tag: string) => {
		const node: any = {
			tagName: tag.toUpperCase(),
			parentNode: null as any,
			children: [] as any[],
			style: { overflow: '' },
			appendChild(child: any) {
				if (child.parentNode && child.parentNode !== this) {
					child.parentNode.removeChild(child);
				}
				if (!this.children.includes(child)) {
					this.children.push(child);
				}
				child.parentNode = this;
				return child;
			},
			removeChild(child: any) {
				const idx = this.children.indexOf(child);
				if (idx !== -1) {
					this.children.splice(idx, 1);
				}
				if (child.parentNode === this) {
					child.parentNode = null;
				}
				return child;
			},
			contains(other: any) {
				return other === this || this.children.includes(other);
			}
		};
		return node;
	};

	const body = makeNode('body');
	const fakeWindow: any = {
		addEventListener(type: string, fn: (ev: any) => void, capture = false) {
			const list = listeners.get(type) ?? [];
			list.push({ fn, capture: Boolean(capture) });
			listeners.set(type, list);
		},
		removeEventListener(type: string, fn: (ev: any) => void, capture = false) {
			const list = listeners.get(type);
			if (!list) return;
			const idx = list.findIndex((item) => item.fn === fn && item.capture === Boolean(capture));
			if (idx !== -1) list.splice(idx, 1);
		},
		dispatchEvent(ev: any) {
			const list = [...(listeners.get(ev.type) ?? [])];
			let stopped = false;
			ev.defaultPrevented = false;
			ev.preventDefault = () => {
				ev.defaultPrevented = true;
			};
			ev.stopPropagation = () => {};
			ev.stopImmediatePropagation = () => {
				stopped = true;
			};
			// Capture phase first, then bubble phase
			for (const item of list.filter((l) => l.capture)) {
				if (stopped) break;
				item.fn(ev);
			}
			for (const item of list.filter((l) => !l.capture)) {
				if (stopped) break;
				item.fn(ev);
			}
			return !ev.defaultPrevented;
		}
	};

	const fakeDocument: any = {
		body,
		querySelector: (selector: string) => (selector === 'body' ? body : null),
		createElement: (tag: string) => makeNode(tag)
	};

	return { fakeWindow, fakeDocument, body, makeNode };
}

describe('echo/portal utility', () => {
	const origWindow = (globalThis as any).window;
	const origDocument = (globalThis as any).document;

	afterEach(() => {
		(globalThis as any).window = origWindow;
		(globalThis as any).document = origDocument;
	});

	it('echoPortal attaches node to document.body and removes it on destroy', () => {
		const env = createMinimalDomEnv();
		(globalThis as any).window = env.fakeWindow;
		(globalThis as any).document = env.fakeDocument;

		const container = env.makeNode('div');
		const floating = env.makeNode('div');
		container.appendChild(floating);

		const action = echoPortal(floating);
		expect(floating.parentNode).toBe(env.body);
		expect(env.body.contains(floating)).toBe(true);
		expect(container.children).not.toContain(floating);

		action.destroy();
		expect(floating.parentNode).toBeNull();
		expect(env.body.contains(floating)).toBe(false);
	});

	it('registerEchoEscapeLayer enforces LIFO order in capture phase ahead of bubble listener', () => {
		const env = createMinimalDomEnv();
		(globalThis as any).window = env.fakeWindow;
		(globalThis as any).document = env.fakeDocument;

		const calls: string[] = [];
		const bubbleSpy = vi.fn(() => calls.push('bubble'));
		env.fakeWindow.addEventListener('keydown', bubbleSpy, false);

		let unreg1: () => void = () => {};
		let unreg2: () => void = () => {};
		unreg1 = registerEchoEscapeLayer(() => {
			calls.push('layer1');
			unreg1();
		});
		unreg2 = registerEchoEscapeLayer(() => {
			calls.push('layer2');
			unreg2();
		});
		expect(getEchoEscapeStackDepth()).toBe(2);

		env.fakeWindow.dispatchEvent({ type: 'keydown', key: 'Escape' });
		expect(calls).toEqual(['layer2']);
		expect(bubbleSpy).not.toHaveBeenCalled();
		expect(getEchoEscapeStackDepth()).toBe(1);

		env.fakeWindow.dispatchEvent({ type: 'keydown', key: 'Escape' });
		expect(calls).toEqual(['layer2', 'layer1']);
		expect(bubbleSpy).not.toHaveBeenCalled();
		expect(getEchoEscapeStackDepth()).toBe(0);

		env.fakeWindow.dispatchEvent({ type: 'keydown', key: 'Escape' });
		expect(bubbleSpy).toHaveBeenCalledTimes(1);
		expect(getEchoEscapeStackDepth()).toBe(0);

		env.fakeWindow.removeEventListener('keydown', bubbleSpy, false);
	});

	it('lockEchoBodyScroll reference-counts locks and restores original overflow idempotently', () => {
		const env = createMinimalDomEnv();
		(globalThis as any).window = env.fakeWindow;
		(globalThis as any).document = env.fakeDocument;
		env.body.style.overflow = 'auto';

		const unlock1 = lockEchoBodyScroll();
		expect(getEchoBodyScrollLockCount()).toBe(1);
		expect(env.body.style.overflow).toBe('hidden');

		const unlock2 = lockEchoBodyScroll();
		expect(getEchoBodyScrollLockCount()).toBe(2);
		expect(env.body.style.overflow).toBe('hidden');

		unlock1();
		expect(getEchoBodyScrollLockCount()).toBe(1);
		expect(env.body.style.overflow).toBe('hidden');

		// Double call must be idempotent and not decrement count again
		unlock1();
		expect(getEchoBodyScrollLockCount()).toBe(1);
		expect(env.body.style.overflow).toBe('hidden');

		unlock2();
		expect(getEchoBodyScrollLockCount()).toBe(0);
		expect(env.body.style.overflow).toBe('auto');
	});

	it('computeFloatingPosition handles auto-flip and viewport clamping', () => {
		// Auto-flip top -> bottom near top edge
		const flipDown = computeFloatingPosition(
			{ top: 4, bottom: 28, left: 100, right: 180, width: 80, height: 24 },
			{ width: 120, height: 40 },
			{ width: 800, height: 600 },
			{ placement: 'top', align: 'center', offset: 6, padding: 8 }
		);
		expect(flipDown.placement).toBe('bottom');
		expect(flipDown.top).toBeGreaterThanOrEqual(28);

		// Horizontal clamp right edge
		const clampRight = computeFloatingPosition(
			{ top: 50, bottom: 80, left: 360, right: 390, width: 30, height: 30 },
			{ width: 240, height: 100 },
			{ width: 400, height: 600 },
			{ placement: 'bottom', align: 'start', offset: 4, padding: 8 }
		);
		expect(clampRight.left).toBe(400 - 240 - 8);

		// Horizontal clamp left edge
		const clampLeft = computeFloatingPosition(
			{ top: 50, bottom: 80, left: 10, right: 40, width: 30, height: 30 },
			{ width: 240, height: 100 },
			{ width: 400, height: 600 },
			{ placement: 'bottom', align: 'end', offset: 4, padding: 8 }
		);
		expect(clampLeft.left).toBe(8);

		// Auto-flip submenu right -> left near right edge
		const flipLeft = computeFloatingPosition(
			{ top: 100, bottom: 130, left: 260, right: 380, width: 120, height: 30 },
			{ width: 200, height: 120 },
			{ width: 400, height: 600 },
			{ placement: 'right', align: 'start', offset: 4, padding: 8 }
		);
		expect(flipLeft.placement).toBe('left');
		expect(flipLeft.left).toBeLessThan(260);
	});

	it('static contracts for portalized primitives, Enter confirm, and EchoSwitch i18n', () => {
		for (const file of [
			'EchoModal.svelte',
			'EchoConfirmDialog.svelte',
			'EchoDropdown.svelte',
			'EchoDropdownSub.svelte',
			'EchoTooltip.svelte'
		]) {
			const src = fs.readFileSync(path.join(UI_DIR, file), 'utf-8');
			expect(src, `${file} must use echoPortal`).toContain('echoPortal');
		}

		const confirmSrc = fs.readFileSync(path.join(UI_DIR, 'EchoConfirmDialog.svelte'), 'utf-8');
		expect(confirmSrc).toContain("event.key !== 'Enter'");

		const switchSrc = fs.readFileSync(path.join(UI_DIR, 'EchoSwitch.svelte'), 'utf-8');
		expect(switchSrc).toContain('echo.common.enabled');
		expect(switchSrc).toContain('echo.common.disabled');
	});
});
