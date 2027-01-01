import { describe, it, expect } from 'vitest';
import { formatEchoDesktopEncoderLabel } from '$lib/apis/echo/desktop';
import {
	emptyTabs,
	setMainChatTab,
	openTabInSidePanel,
	activateTab,
	findEchoDesktopTab,
	findUnassignedEchoDesktopTab,
	getOpenEchoDesktopDeviceIds,
	deduplicateEchoDesktopTabs,
	type PanelTab
} from '$lib/components/chat/ChatTabs/tabs';

const desktopTab = (id: string, desktopDeviceId?: string, label = 'Bureau'): PanelTab => ({
	id,
	kind: 'echo-desktop',
	label,
	...(desktopDeviceId !== undefined ? { desktopDeviceId } : {})
});

describe('EchoDesktop tab helpers', () => {
	it('findEchoDesktopTab matches by deviceId or falls back to first echo-desktop tab', () => {
		const tabs: PanelTab[] = [
			{ id: 'main-chat', kind: 'chat', label: 'Chat' },
			desktopTab('echo-desktop:pc-1', 'pc-1', 'PC 1'),
			desktopTab('echo-desktop:pc-2', 'pc-2', 'PC 2')
		];

		expect(findEchoDesktopTab(tabs, 'pc-2')?.id).toBe('echo-desktop:pc-2');
		expect(findEchoDesktopTab(tabs, 'pc-3')).toBeUndefined();
		expect(findEchoDesktopTab(tabs)?.id).toBe('echo-desktop:pc-1');
		expect(findEchoDesktopTab(tabs, '')?.id).toBe('echo-desktop:pc-1');
		expect(findEchoDesktopTab([{ id: 'main-chat', kind: 'chat', label: 'Chat' }])).toBeUndefined();
	});

	it('findUnassignedEchoDesktopTab returns the first unassigned echo-desktop tab', () => {
		const tabsWithUnassigned: PanelTab[] = [
			desktopTab('echo-desktop:pc-1', 'pc-1', 'PC 1'),
			desktopTab('echo-desktop', undefined, 'Bureau'),
			desktopTab('echo-desktop-2', '', 'Bureau 2')
		];
		expect(findUnassignedEchoDesktopTab(tabsWithUnassigned)?.id).toBe('echo-desktop');

		const allAssigned: PanelTab[] = [
			{ id: 'echo-codex', kind: 'echo-codex', label: 'Codex' },
			desktopTab('echo-desktop:pc-1', 'pc-1', 'PC 1')
		];
		expect(findUnassignedEchoDesktopTab(allAssigned)).toBeUndefined();
	});

	it('getOpenEchoDesktopDeviceIds collects unique non-empty ids and honors excludeTabId', () => {
		const tabs: PanelTab[] = [
			{ id: 'echo-codex', kind: 'echo-codex', label: 'Codex' },
			desktopTab('d1', 'pc-1', 'PC 1'),
			desktopTab('d2', '', 'Unassigned'),
			desktopTab('d3', 'pc-2', 'PC 2'),
			desktopTab('d4', 'pc-1', 'PC 1 dup')
		];

		expect(getOpenEchoDesktopDeviceIds(tabs)).toEqual(['pc-1', 'pc-2']);
		expect(getOpenEchoDesktopDeviceIds(tabs, 'd3')).toEqual(['pc-1']);
		expect(getOpenEchoDesktopDeviceIds(tabs, 'd1')).toEqual(['pc-2', 'pc-1']);
	});

	it('deduplicateEchoDesktopTabs removes duplicate deviceIds while preserving distinct devices and unassigned tabs cleanly', () => {
		let state = setMainChatTab(emptyTabs(), true);
		state = openTabInSidePanel(state, { id: 'echo-codex', kind: 'echo-codex', label: 'Codex' });
		state = openTabInSidePanel(state, desktopTab('d1', 'pc-1', 'PC 1'));
		state = openTabInSidePanel(state, desktopTab('d2', 'pc-2', 'PC 2'));
		state = openTabInSidePanel(state, desktopTab('d1-dup', 'pc-1', 'PC 1 Dup'));
		state = openTabInSidePanel(state, desktopTab('u1', undefined, 'Unassigned 1'));
		state = openTabInSidePanel(state, desktopTab('u2', '', 'Unassigned 2'));
		state = activateTab(state, 'u2');

		const deduped = deduplicateEchoDesktopTabs(state);

		expect(deduped.tabs.map((t) => t.id)).toEqual([
			'main-chat',
			'echo-codex',
			'd1',
			'd2',
			'u1'
		]);
		expect(deduped.tabs.some((t) => t.id === 'd1-dup')).toBe(false);
		expect(deduped.tabs.some((t) => t.id === 'u2')).toBe(false);
		expect(deduped.activeId).not.toBe('u2');
		expect(deduped.history).not.toContain('d1-dup');
		expect(deduped.history).not.toContain('u2');
		for (const group of deduped.groups) {
			expect(group.tabIds).not.toContain('d1-dup');
			expect(group.tabIds).not.toContain('u2');
		}
	});

	it('deduplicateEchoDesktopTabs keeps state intact when two distinct devices are open', () => {
		let state = setMainChatTab(emptyTabs(), true);
		state = openTabInSidePanel(state, desktopTab('echo-desktop:pc-a', 'pc-a', 'PC A'));
		state = openTabInSidePanel(state, desktopTab('echo-desktop:pc-b', 'pc-b', 'PC B'));

		const deduped = deduplicateEchoDesktopTabs(state);
		expect(deduped).toEqual(state);
	});

	it('formatEchoDesktopEncoderLabel distinguishes D3D11 zero-copy from GDI pipelines', () => {
		expect(formatEchoDesktopEncoderLabel('h264_nvenc+dda')).toBe('h264_nvenc (D3D11 zero-copy)');
		expect(formatEchoDesktopEncoderLabel('h264_amf+dda')).toBe('h264_amf (D3D11 zero-copy)');
		expect(formatEchoDesktopEncoderLabel('h264_nvenc')).toBe('h264_nvenc (GDI + GPU)');
		expect(formatEchoDesktopEncoderLabel('h264_qsv')).toBe('h264_qsv (GDI + GPU)');
		expect(formatEchoDesktopEncoderLabel('libx264')).toBe('libx264 (GDI + CPU)');
		expect(formatEchoDesktopEncoderLabel('jpeg')).toBe('jpeg (GDI)');
		expect(formatEchoDesktopEncoderLabel('')).toBe('');
		expect(formatEchoDesktopEncoderLabel(null)).toBe('');
	});
});
