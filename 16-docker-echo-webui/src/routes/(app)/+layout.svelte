<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.2 -->
<script lang="ts">
	import { getContext, onDestroy, onMount, type Snippet } from 'svelte';
	import { get, type Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import { SHELL_LIMITS } from '$lib/constants';
	import {
		banners,
		chatId,
		config,
		mobile,
		models,
		settings,
		showTabs,
		tools,
		user
	} from '$lib/stores';
	import { checkHealthHead, getBackendConfig, getModels, getTools } from '$lib/apis';
	import { getSessionUser } from '$lib/apis/auths';
	import { createNewChat } from '$lib/apis/chats';
	import { getBanners } from '$lib/apis/configs';
	import { getUserSettings } from '$lib/apis/users';
	import {
		registerEchoHostComponents,
		type EchoHostComponent
	} from '$lib/stores/echo/hostComponents';
	import {
		echoTabOpenRequest,
		echoVaultTarget,
		refreshEchoChannels,
		refreshEchoLlmCatalog,
		requestEchoTabOpen,
		startEchoWmStream,
		subscribeEchoWmEvents,
		type EchoTabKind
	} from '$lib/stores/echo';
	import { getTtsCapabilities, synthesizeOpenAISpeech } from '$lib/apis/audio';
	import type { SettingsTabId } from '$lib/utils/settings-search';
	import { emptyTabs, type PanelTabs } from '$lib/components/chat/ChatTabs/tabs';
	import { loadKeybindings, matchesShortcut, Shortcut } from '$lib/shortcuts';
	import { setAppFontFamily, setHighContrastMode, setTextScale } from '$lib/utils/text-scale';
	import { refreshChatList } from '$lib/stores/chatList';
	import BannerComponent from '$lib/components/common/Banner.svelte';
	import AccountPending from '$lib/components/layout/Sidebar/AccountPending.svelte';
	import Sidebar from '$lib/components/layout/Sidebar/Sidebar.svelte';
	import Navbar from '$lib/components/layout/Navbar/Navbar.svelte';
	import InboxHost from '$lib/components/layout/Inbox/InboxHost.svelte';
	import SearchModal from '$lib/components/layout/Modals/SearchModal.svelte';
	import ChatTabs from '$lib/components/chat/ChatTabs/ChatTabs.svelte';
	import NativeDesktop from '$lib/components/desktop/NativeDesktop.svelte';
	import EchoMarkdown from '$lib/components/chat/Messages/Markdown/EchoMarkdown.svelte';
	import Messages from '$lib/components/chat/Messages.svelte';
	import EchoCloneHud from '$lib/components/echo/EchoCloneHud.svelte';
	import ConfirmDialog from '$lib/components/chat/ConfirmDialog.svelte';
	import EchoAutomationModal from '$lib/components/automations/EchoAutomationModal.svelte';
	import RichTextInputDipBridge from '$lib/components/common/RichTextInputDipBridge.svelte';
	import EchoSettingsModal from '$lib/components/settings/EchoSettingsModal.svelte';
	import EchoChangelogModal from '$lib/components/common/EchoChangelogModal.svelte';
	import { isEmbedWindow } from '$lib/utils/embedWindows';

	let { children }: { children: Snippet } = $props();

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let keepAliveTimer: ReturnType<typeof setInterval> | null = null;
	let stopWm: (() => void) | null = null;
	let unsubscribeWm: (() => void) | null = null;
	let mediaCleanup: (() => void) | null = null;

	let searchOpen = $state(false);
	let settingsOpen = $state(false);
	let settingsTab = $state<SettingsTabId>('general');
	let changelogOpen = $state(false);
	let navbarTitle = $state('');
	let tabsState = $state<PanelTabs>(emptyTabs());
	let embedActionConfirm = $state<{ prompt: string; submit: boolean } | null>(null);

	function openSettings(tab: SettingsTabId = 'general') {
		settingsTab = tab;
		settingsOpen = true;
	}

	async function handleTtsPreview(payload: { text: string; voice: string; rate: number; pitch: number }) {
		const activeToken = localStorage.getItem('token') ?? '';
		const res = await synthesizeOpenAISpeech(activeToken, {
			input: payload.text,
			voice: payload.voice || undefined,
			speed: payload.rate,
			pitch: payload.pitch
		});
		const blob = await res.blob();
		const url = URL.createObjectURL(blob);
		const audio = new Audio(url);
		audio.onended = () => URL.revokeObjectURL(url);
		audio.onerror = () => URL.revokeObjectURL(url);
		await audio.play();
	}

	$effect(() => {
		const req = $echoTabOpenRequest;
		if (req?.kind === 'echo-vault' && !$page.url.pathname.startsWith('/c/')) {
			echoVaultTarget.set({
				openSchema: typeof req.payload?.openSchema === 'string' ? req.payload.openSchema : undefined,
				ts: Date.now()
			});
			echoTabOpenRequest.set(null);
			void goto('/workspace/vault');
		}
	});

	$effect(() => {
		const tabParam = $page.url.searchParams.get('settings');
		if (tabParam) {
			openSettings(tabParam as SettingsTabId);
		}
	});

	const isPending = $derived($user?.role === 'pending');

	async function hydrateWorkspaceData(token: string) {
		const [nextBanners, nextTools, nextSettings, nextModels] = await Promise.allSettled([
			getBanners(token),
			getTools(token),
			getUserSettings(token),
			getModels(token)
		]);
		if (nextBanners.status === 'fulfilled') banners.set(nextBanners.value);
		if (nextTools.status === 'fulfilled') tools.set(nextTools.value);
		if (nextSettings.status === 'fulfilled' && nextSettings.value) {
			settings.set(nextSettings.value);
			if (typeof nextSettings.value.textScale === 'number') {
				setTextScale(nextSettings.value.textScale);
			}
			if (typeof nextSettings.value.fontFamily === 'string') {
				setAppFontFamily(nextSettings.value.fontFamily);
			}
			if (typeof nextSettings.value.highContrastMode === 'boolean') {
				setHighContrastMode(nextSettings.value.highContrastMode);
			}
		}
		if (nextModels.status === 'fulfilled') models.set(nextModels.value);
	}

	async function handleNewChat() {
		const token = localStorage.getItem('token') ?? '';
		try {
			const created = await createNewChat(token, {
				title: 'New Chat',
				history: { messages: {} }
			});
			if (created?.id) {
				await refreshChatList(token, { refreshPinned: true });
				await goto(`/c/${created.id}`);
				return;
			}
		} catch {
			// Fallback navigation racine
		}
		chatId.set('');
		navbarTitle = '';
		await goto('/');
	}

	function handleOpenTab(event: Event) {
		const detail = (
			event as CustomEvent<{ chatId?: string; tab?: string; payload?: Record<string, unknown> }>
		).detail;
		if (detail?.tab) {
			requestEchoTabOpen(detail.chatId ?? get(chatId), detail.tab as EchoTabKind, detail.payload);
			showTabs.set(true);
		}
	}

	function handleChannelInvite() {
		void refreshEchoChannels();
	}

	function handleCodexHash() {
		if (typeof window !== 'undefined' && window.location.hash.startsWith('#codex:')) {
			const target = window.location.hash.slice('#codex:'.length);
			window.echoOpenCodex?.(target);
		}
	}

	function handleKeydown(event: KeyboardEvent) {
		const bindings = loadKeybindings();
		if (matchesShortcut(event, Shortcut.SEARCH, { bindings })) {
			event.preventDefault();
			searchOpen = true;
		} else if (matchesShortcut(event, Shortcut.NEW_CHAT, { bindings })) {
			event.preventDefault();
			void handleNewChat();
		} else if (matchesShortcut(event, Shortcut.CLOSE_MODAL, { bindings }) && searchOpen) {
			searchOpen = false;
		}
	}

	function handleEmbedMessage(event: MessageEvent) {
		if (!isEmbedWindow(event.source) || !event.data || typeof event.data !== 'object') return;
		const { type, data } = event.data as { type?: string; data?: unknown };
		if (type === 'input:prompt' || type === 'input:prompt:submit' || type === 'action:submit') {
			const promptText = typeof data === 'string' ? data : '';
			if (!promptText) return;
			embedActionConfirm = {
				prompt: promptText,
				submit: type !== 'input:prompt'
			};
		}
	}

	function handleOpenSettingsEvent(event: Event) {
		const detail = (event as CustomEvent<{ tab?: SettingsTabId }>).detail;
		openSettings(detail?.tab ?? 'general');
	}

	onMount(() => {
		registerEchoHostComponents({
			Markdown: EchoMarkdown as unknown as EchoHostComponent,
			Messages: Messages as unknown as EchoHostComponent,
			NativeDesktop: NativeDesktop as unknown as EchoHostComponent,
			AutomationModal: EchoAutomationModal as unknown as EchoHostComponent,
			RichTextInput: RichTextInputDipBridge as unknown as EchoHostComponent
		});

		const currentUser = get(user);
		if (!currentUser) {
			const redirect = encodeURIComponent(`${get(page).url.pathname}${get(page).url.search}`);
			void goto(`/auth?redirect=${redirect}`);
			return;
		}
		if (currentUser.role !== 'user' && currentUser.role !== 'admin') {
			return;
		}

		const mq = window.matchMedia('(max-width: 767px)');
		const applyMobile = () => mobile.set(mq.matches);
		applyMobile();
		mq.addEventListener?.('change', applyMobile);
		mediaCleanup = () => mq.removeEventListener?.('change', applyMobile);

		const token = localStorage.getItem('token') ?? '';
		void hydrateWorkspaceData(token);
		void refreshEchoLlmCatalog();
		void refreshEchoChannels();

		stopWm = startEchoWmStream(() => get(chatId));
		unsubscribeWm = subscribeEchoWmEvents((frame) => {
			if (frame.type === 'echo_access_updated') {
				const activeToken = localStorage.getItem('token') ?? '';
				void Promise.allSettled([
					getSessionUser(activeToken).then((u) => user.set(u)),
					getBackendConfig().then((c) => c && config.set(c)),
					getModels(activeToken).then((m) => models.set(m)),
					getTools(activeToken).then((t) => tools.set(t))
				]);
			}
		});

		keepAliveTimer = setInterval(() => {
			void checkHealthHead();
		}, SHELL_LIMITS.keepAliveMs);

		window.addEventListener('echo:open-tab', handleOpenTab);
		window.addEventListener('echo:open-settings', handleOpenSettingsEvent);
		window.addEventListener('echo:channel-invite', handleChannelInvite);
		window.addEventListener('hashchange', handleCodexHash);
		window.addEventListener('keydown', handleKeydown);
		window.addEventListener('message', handleEmbedMessage);
		handleCodexHash();

		return () => {
			window.removeEventListener('echo:open-tab', handleOpenTab);
			window.removeEventListener('echo:open-settings', handleOpenSettingsEvent);
			window.removeEventListener('echo:channel-invite', handleChannelInvite);
			window.removeEventListener('hashchange', handleCodexHash);
			window.removeEventListener('keydown', handleKeydown);
			window.removeEventListener('message', handleEmbedMessage);
		};
	});

	onDestroy(() => {
		if (keepAliveTimer !== null) clearInterval(keepAliveTimer);
		stopWm?.();
		unsubscribeWm?.();
		mediaCleanup?.();
	});
</script>

{#if isPending}
	<AccountPending />
{:else if $user}
	<div class="flex h-dvh w-full overflow-hidden bg-white text-gray-900 dark:bg-gray-900 dark:text-gray-100">
		<Sidebar
			onNewChat={handleNewChat}
			onOpenSearch={() => (searchOpen = true)}
			onOpenSettings={() => openSettings('general')}
		/>
		<div class="flex min-w-0 flex-1 flex-col">
			{#each $banners as banner (banner.id)}
				<BannerComponent {banner} />
			{/each}
			<Navbar bind:title={navbarTitle} />
			<div class="flex min-h-0 flex-1 overflow-hidden">
				<div class="min-w-0 flex-1 overflow-y-auto">
					{@render children()}
				</div>
				{#if $showTabs}
					<div class="w-[46%] min-w-[320px] max-w-[720px] border-l border-gray-200 dark:border-gray-800">
						<ChatTabs chatId={$chatId} bind:tabs={tabsState} />
					</div>
				{/if}
			</div>
		</div>
	</div>
	<InboxHost />
	<SearchModal bind:show={searchOpen} />
	<EchoSettingsModal
		bind:show={settingsOpen}
		initialTab={settingsTab}
		ttsCapabilitiesLoader={() => getTtsCapabilities(localStorage.getItem('token') ?? '')}
		ttsPreviewFn={handleTtsPreview}
	/>
	<EchoChangelogModal bind:show={changelogOpen} />
	<EchoCloneHud />
	{#if embedActionConfirm}
		<ConfirmDialog
			show={true}
			title={$i18n.t('echo.confirm.title', { defaultValue: 'Confirmation' })}
			message={embedActionConfirm.prompt}
			onConfirm={() => {
				const pending = embedActionConfirm;
				embedActionConfirm = null;
				if (pending) {
					window.dispatchEvent(new CustomEvent('echo:embed-prompt', { detail: pending }));
				}
			}}
			onCancel={() => (embedActionConfirm = null)}
		/>
	{/if}
{/if}
