<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.2 -->
<script lang="ts">
	import { getContext, mount, onDestroy, onMount, unmount, type Snippet } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import Sortable from 'sortablejs';
	import { createEchoTerminalConnection, type TerminalConnection } from '$lib/apis/terminal';
	import {
		echoOpenSecondaryTabsCount,
		echoTabOpenRequest,
		type EchoTabOpenRequest
	} from '$lib/stores/echo';
	import EchoCognitionTab from '$lib/components/echo/EchoCognitionTab.svelte';
	import EchoCodexTab from '$lib/components/echo/EchoCodexTab.svelte';
	import EchoBrowserTab from '$lib/components/echo/EchoBrowserTab.svelte';
	import EchoCanvasTab from '$lib/components/echo/EchoCanvasTab.svelte';
	import EchoDesktopTab from '$lib/components/echo/EchoDesktopTab.svelte';
	import EchoSideChatTab from '$lib/components/echo/EchoSideChatTab.svelte';
	import EchoSftpBrowser from '$lib/components/echo/EchoSftpBrowser.svelte';
	import EchoTerminalHeader from '$lib/components/echo/EchoTerminalHeader.svelte';
	import XTerminal from './XTerminal.svelte';
	import {
		activateTab,
		addTab,
		emptyTabs,
		mainChatTabId,
		moveTab,
		moveTabToGroup,
		panelPositions,
		removeTab,
		resizeSplit,
		setSplitTabs,
		splitGroup,
		type PanelTab,
		type PanelTabs
	} from './tabs';

	interface Props {
		chatId?: string;
		connection?: TerminalConnection | null;
		tabs?: PanelTabs;
		parentModelId?: string;
		readOnly?: boolean;
		onTabsChange?: (next: PanelTabs) => void;
		onCloseSideChat?: (tab: PanelTab) => void;
		chatContent?: Snippet;
		className?: string;
	}

	const MOBILE_BREAKPOINT_PX = 768;

	let {
		chatId = '',
		connection = null,
		tabs = $bindable(emptyTabs()),
		parentModelId = '',
		readOnly = false,
		onTabsChange,
		onCloseSideChat,
		chatContent,
		className = ''
	}: Props = $props();

	const i18n: Writable<i18nType> = getContext('i18n');

	let containerEl: HTMLDivElement | undefined = $state();
	let isMobileViewport = $state(false);
	let drawerOpen = $state(false);
	let activeDragDivider: {
		id: string;
		direction: 'horizontal' | 'vertical';
		startPos: number;
		startRatio: number;
		size: number;
	} | null = null;
	let sshViewModes = $state<Record<string, 'ssh' | 'split' | 'sftp'>>({});

	const resolvedConnection = $derived(connection ?? createEchoTerminalConnection());
	const positions = $derived(panelPositions(tabs.layout));
	const tabsById = $derived(new Map(tabs.tabs.map((tab) => [tab.id, tab])));
	const secondaryTabsCount = $derived(tabs.tabs.filter((tab) => tab.id !== mainChatTabId).length);
	const isSplit = $derived(tabs.groups.length > 1);

	function updateTabs(next: PanelTabs) {
		tabs = next;
		onTabsChange?.(next);
	}

	function resolveDefaultLabel(kind: PanelTab['kind']): string {
		switch (kind) {
			case 'echo-cognition':
				return $i18n.t('echo.shell.tabs.label_cognition');
			case 'echo-codex':
				return $i18n.t('echo.shell.tabs.label_codex');
			case 'echo-browser':
				return $i18n.t('echo.shell.tabs.label_browser');
			case 'echo-canvas':
				return $i18n.t('echo.shell.tabs.label_canvas');
			case 'echo-desktop':
				return $i18n.t('echo.shell.tabs.label_desktop');
			case 'echo-side-chat':
				return $i18n.t('echo.shell.tabs.label_side_chat');
			case 'echo-sftp':
				return $i18n.t('echo.shell.tabs.label_sftp');
			case 'terminal':
				return $i18n.t('echo.shell.tabs.label_terminal');
			default:
				return $i18n.t('echo.shell.tabs.label_chat');
		}
	}

	function handleCloseTab(tab: PanelTab) {
		if (tab.kind === 'echo-side-chat') onCloseSideChat?.(tab);
		updateTabs(removeTab(tabs, tab.id));
	}

	function mountSideChat(node: HTMLElement, tab: PanelTab) {
		const instance = mount(EchoSideChatTab as any, {
			target: node,
			context: new Map([['i18n', i18n]]),
			props: {
				chatId: tab.chatId || chatId,
				sideChatId: tab.sideChatId || '',
				tabId: tab.id,
				parentModelId
			},
			events: {
				closed: () => handleCloseTab(tab)
			}
		});
		return {
			destroy() {
				void unmount(instance);
			}
		};
	}

	function handleSplitTab(tabId: string, groupId: string) {
		updateTabs(splitGroup(tabs, tabId, groupId, 'right'));
	}

	function handleToggleSplit() {
		updateTabs(setSplitTabs(tabs, !isSplit));
	}

	function handleTabOpenRequest(req: EchoTabOpenRequest | null) {
		if (!req) return;
		if (req.chatId && req.chatId !== chatId) return;
		const id =
			req.kind === 'echo-desktop' && req.payload?.deviceId
				? `echo-desktop:${req.payload.deviceId}`
				: req.kind === 'terminal' && req.payload?.sessionId
					? `terminal:${req.payload.sessionId}`
					: req.kind;
		const tab: PanelTab = {
			id,
			kind: req.kind === 'echo-vault' ? 'echo-codex' : req.kind,
			label: req.payload?.name || resolveDefaultLabel(req.kind === 'echo-vault' ? 'echo-codex' : req.kind),
			chatId: req.chatId || chatId,
			sessionId: req.payload?.sessionId,
			desktopDeviceId: req.payload?.deviceId,
			terminalMode: req.payload?.mode,
			terminalAccountId: req.payload?.accountId,
			terminalTarget: req.payload?.target,
			agentLocked: req.payload?.agentLocked
		};
		if (req.kind === 'echo-vault') return;
		updateTabs(addTab(tabs, tab));
		if (isMobileViewport) drawerOpen = true;
		echoTabOpenRequest.set(null);
	}

	function sortableTabs(node: HTMLElement, groupId: string) {
		let nextSibling: ChildNode | null = null;
		const sortable = new Sortable(node, {
			animation: 150,
			direction: 'horizontal',
			draggable: '[data-panel-tab]',
			handle: '[role="tab"]',
			delay: 200,
			delayOnTouchOnly: true,
			touchStartThreshold: 5,
			supportPointer: false,
			fallbackOnBody: true,
			ghostClass: 'opacity-40',
			onStart: ({ item }) => {
				nextSibling = item.nextSibling;
			},
			onEnd: ({ item, from, to }) => {
				const tabId = item.dataset.panelTab;
				const targetGroupId = to.dataset.groupId || groupId;
				const order = Array.from(to.querySelectorAll<HTMLElement>('[data-panel-tab]'))
					.map((el) => el.dataset.panelTab)
					.filter((value): value is string => Boolean(value));
				from.insertBefore(item, nextSibling?.parentNode === from ? nextSibling : null);
				if (!tabId) return;
				if (targetGroupId !== groupId) {
					updateTabs(moveTabToGroup(tabs, tabId, targetGroupId));
				} else {
					updateTabs(moveTab(tabs, tabId, order.indexOf(tabId)));
				}
			}
		});
		return {
			destroy() {
				sortable.destroy();
			}
		};
	}

	function startDividerDrag(
		event: PointerEvent,
		divider: { id: string; direction: 'horizontal' | 'vertical'; ratio: number }
	) {
		if (!containerEl) return;
		const rect = containerEl.getBoundingClientRect();
		const target = event.currentTarget as HTMLElement;
		target.setPointerCapture(event.pointerId);
		activeDragDivider = {
			id: divider.id,
			direction: divider.direction,
			startPos: divider.direction === 'horizontal' ? event.clientX : event.clientY,
			startRatio: divider.ratio,
			size: divider.direction === 'horizontal' ? rect.width : rect.height
		};
	}

	function onDividerMove(event: PointerEvent) {
		if (!activeDragDivider || !activeDragDivider.size) return;
		const currentPos =
			activeDragDivider.direction === 'horizontal' ? event.clientX : event.clientY;
		const delta = (currentPos - activeDragDivider.startPos) / activeDragDivider.size;
		updateTabs({
			...tabs,
			layout: resizeSplit(tabs.layout, activeDragDivider.id, activeDragDivider.startRatio + delta)
		});
	}

	function endDividerDrag() {
		activeDragDivider = null;
	}

	function syncViewport() {
		if (typeof window === 'undefined') return;
		isMobileViewport = window.innerWidth < MOBILE_BREAKPOINT_PX;
		if (!isMobileViewport) drawerOpen = false;
	}

	$effect(() => {
		echoOpenSecondaryTabsCount.set(secondaryTabsCount);
	});

	$effect(() => {
		const req = $echoTabOpenRequest;
		if (req) handleTabOpenRequest(req);
	});

	onMount(() => {
		syncViewport();
		window.addEventListener('resize', syncViewport);
	});

	onDestroy(() => {
		if (typeof window !== 'undefined') {
			window.removeEventListener('resize', syncViewport);
		}
		echoOpenSecondaryTabsCount.set(0);
	});
</script>

{#snippet tabPanel(tab: PanelTab, isActive: boolean)}
	<div class="h-full w-full min-h-0 overflow-hidden" class:hidden={!isActive}>
		{#if tab.kind === 'chat'}
			{@render chatContent?.()}
		{:else if tab.kind === 'echo-cognition'}
			<EchoCognitionTab chatId={tab.chatId || chatId} />
		{:else if tab.kind === 'echo-codex'}
			<EchoCodexTab chatId={tab.chatId || chatId} />
		{:else if tab.kind === 'echo-browser'}
			<EchoBrowserTab chatId={tab.chatId || chatId} />
		{:else if tab.kind === 'echo-canvas'}
			<EchoCanvasTab chatId={tab.chatId || chatId} />
		{:else if tab.kind === 'echo-desktop'}
			<EchoDesktopTab deviceId={tab.desktopDeviceId || ''} active={isActive} />
		{:else if tab.kind === 'echo-side-chat'}
			<div class="flex h-full min-h-0 flex-1 flex-col" use:mountSideChat={tab}></div>
		{:else if tab.kind === 'echo-sftp'}
			<EchoSftpBrowser
				chatId={tab.chatId || chatId}
				accountId={tab.terminalAccountId || ''}
				targetLabel={tab.terminalTarget || tab.label}
				mode="tab"
				embedded={true}
			/>
		{:else if tab.kind === 'terminal'}
			{@const viewMode = sshViewModes[tab.id] ?? 'ssh'}
			<div class="flex h-full min-h-0 flex-col">
				<EchoTerminalHeader
					sessionId={tab.sessionId || ''}
					terminalName={tab.label}
					terminalMode={tab.terminalMode || 'local'}
					terminalTarget={tab.terminalTarget || ''}
					agentLocked={Boolean(tab.agentLocked)}
					sshViewMode={viewMode}
					onChangeSshViewMode={(mode) => {
						sshViewModes = { ...sshViewModes, [tab.id]: mode };
					}}
				/>
				<div class="min-h-0 flex-1">
					{#if tab.terminalMode === 'ssh' && viewMode === 'sftp'}
						<EchoSftpBrowser
							chatId={tab.chatId || chatId}
							accountId={tab.terminalAccountId || ''}
							targetLabel={tab.terminalTarget || tab.label}
							mode="tab"
							embedded={true}
						/>
					{:else if tab.sessionId}
						<XTerminal
							connection={tab.connection || resolvedConnection}
							chatId={tab.chatId || chatId || null}
							sessionId={tab.sessionId}
							active={isActive}
							{readOnly}
							onUnavailable={() => {}}
						/>
					{:else}
						<div class="flex h-full items-center justify-center p-4 text-xs text-gray-500">
							{$i18n.t('echo.shell.tabs.terminal_unavailable')}
						</div>
					{/if}
				</div>
			</div>
		{/if}
	</div>
{/snippet}

{#snippet tabBar(groupId: string, tabIds: string[], activeId: string)}
	<div
		class="flex h-9 shrink-0 items-center gap-1 overflow-x-auto border-b border-gray-200 bg-gray-50 px-1.5 dark:border-gray-800 dark:bg-gray-900"
		role="tablist"
		data-group-id={groupId}
		use:sortableTabs={groupId}
	>
		{#each tabIds as id (id)}
			{@const tab = tabsById.get(id)}
			{#if tab}
				<div
					class="group flex shrink-0 items-center gap-1 rounded-md px-2 py-1 text-xs transition-colors {activeId ===
					id
						? 'bg-white text-gray-900 shadow-sm dark:bg-gray-800 dark:text-gray-100'
						: 'text-gray-600 hover:bg-gray-200/70 dark:text-gray-400 dark:hover:bg-gray-800/70'}"
					data-panel-tab={id}
				>
					<button
						type="button"
						role="tab"
						aria-selected={activeId === id}
						class="max-w-[140px] truncate outline-none"
						onclick={() => updateTabs(activateTab(tabs, id))}
					>
						{tab.label || resolveDefaultLabel(tab.kind)}
					</button>
					{#if tabIds.length > 1 && !isMobileViewport}
						<button
							type="button"
							class="hidden rounded p-0.5 text-gray-400 hover:bg-gray-200 hover:text-gray-700 group-hover:inline-flex dark:hover:bg-gray-700 dark:hover:text-gray-200"
							title={$i18n.t('echo.shell.tabs.split_right')}
							aria-label={$i18n.t('echo.shell.tabs.split_right')}
							onclick={() => handleSplitTab(id, groupId)}
						>
							&#x25EB;
						</button>
					{/if}
					{#if id !== mainChatTabId}
						<button
							type="button"
							class="rounded p-0.5 text-gray-400 hover:bg-gray-200 hover:text-gray-700 dark:hover:bg-gray-700 dark:hover:text-gray-200"
							title={$i18n.t('echo.shell.tabs.close_tab')}
							aria-label={$i18n.t('echo.shell.tabs.close_tab')}
							onclick={() => handleCloseTab(tab)}
						>
							&times;
						</button>
					{/if}
				</div>
			{/if}
		{/each}
		{#if isSplit && !isMobileViewport}
			<button
				type="button"
				class="ml-auto shrink-0 rounded px-1.5 py-0.5 text-[11px] text-gray-500 hover:bg-gray-200 dark:text-gray-400 dark:hover:bg-gray-800"
				onclick={handleToggleSplit}
			>
				{$i18n.t('echo.shell.tabs.merge_panels')}
			</button>
		{/if}
	</div>
{/snippet}

<div bind:this={containerEl} class="relative h-full w-full min-h-0 overflow-hidden {className}">
	{#if isMobileViewport}
		<div class="h-full w-full min-h-0">{@render chatContent?.()}</div>
		{#if secondaryTabsCount > 0}
			<button
				type="button"
				class="fixed bottom-20 right-3 z-30 rounded-full border border-gray-300 bg-white px-3 py-1.5 text-xs font-medium text-gray-800 shadow-lg dark:border-gray-700 dark:bg-gray-900 dark:text-gray-100"
				onclick={() => (drawerOpen = !drawerOpen)}
			>
				{$i18n.t('echo.shell.tabs.toggle_drawer')} ({secondaryTabsCount})
			</button>
		{/if}
		{#if drawerOpen}
			<div
				class="fixed inset-0 z-40 flex flex-col bg-white dark:bg-gray-950"
				role="dialog"
				aria-modal="true"
				aria-label={$i18n.t('echo.shell.tabs.drawer_label')}
			>
				{@render tabBar(
					tabs.activeGroupId,
					tabs.tabs.filter((t) => t.id !== mainChatTabId).map((t) => t.id),
					tabs.activeId
				)}
				<div class="min-h-0 flex-1 overflow-hidden">
					{#each tabs.tabs.filter((t) => t.id !== mainChatTabId) as tab (tab.id)}
						{@render tabPanel(tab, tabs.activeId === tab.id)}
					{/each}
				</div>
				<button
					type="button"
					class="border-t border-gray-200 px-3 py-2 text-xs text-gray-600 dark:border-gray-800 dark:text-gray-300"
					onclick={() => (drawerOpen = false)}
				>
					{$i18n.t('echo.shell.common.dismiss')}
				</button>
			</div>
		{/if}
	{:else if tabs.tabs.length === 0}
		<div class="flex h-full items-center justify-center p-4 text-xs text-gray-500">
			{$i18n.t('echo.shell.tabs.empty')}
		</div>
	{:else}
		{#each tabs.groups as group (group.id)}
			{@const rect = positions.groups[group.id] ?? { left: 0, top: 0, width: 1, height: 1 }}
			<section
				class="absolute flex flex-col overflow-hidden bg-white dark:bg-gray-950"
				style="left:{rect.left * 100}%;top:{rect.top * 100}%;width:{rect.width * 100}%;height:{rect.height * 100}%;"
			>
				{@render tabBar(group.id, group.tabIds, group.activeId)}
				<div class="relative min-h-0 flex-1 overflow-hidden">
					{#each group.tabIds as id (id)}
						{@const tab = tabsById.get(id)}
						{#if tab}
							{@render tabPanel(tab, group.activeId === id)}
						{/if}
					{/each}
				</div>
			</section>
		{/each}
		{#each positions.dividers as divider (divider.id)}
			{@const isHorizontal = divider.direction === 'horizontal'}
			<div
				role="separator"
				aria-label={$i18n.t('echo.shell.tabs.resize_divider')}
				aria-orientation={isHorizontal ? 'vertical' : 'horizontal'}
				class="absolute z-10 bg-gray-200 transition-colors hover:bg-blue-500 dark:bg-gray-800 {isHorizontal
					? 'w-1 -translate-x-1/2 cursor-col-resize'
					: 'h-1 -translate-y-1/2 cursor-row-resize'}"
				style={isHorizontal
					? `left:${(divider.left + divider.width * divider.ratio) * 100}%;top:${divider.top * 100}%;height:${divider.height * 100}%;`
					: `left:${divider.left * 100}%;top:${(divider.top + divider.height * divider.ratio) * 100}%;width:${divider.width * 100}%;`}
				onpointerdown={(event) => startDividerDrag(event, divider)}
				onpointermove={onDividerMove}
				onpointerup={endDividerDrag}
				onpointercancel={endDividerDrag}
			></div>
		{/each}
	{/if}
</div>
