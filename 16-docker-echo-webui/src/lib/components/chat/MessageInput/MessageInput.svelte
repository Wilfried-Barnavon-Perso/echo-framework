<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onDestroy } from 'svelte';
	import { toast } from 'svelte-sonner';
	import i18n from '$lib/i18n';
	import { config, settings, tools as toolsStore } from '$lib/stores';
	import { getEchoToken } from '$lib/apis/echo';
	import { uploadFileWithProgress } from '$lib/apis/files/upload';
	import type { ToolPermissionMode } from '$lib/utils/toolPermissions';
	import type { ChannelMentionCandidateOptions } from '$lib/utils/channelMentions';
	import RichTextInput from '$lib/components/common/RichTextInput.svelte';
	import ValvesModal from '$lib/components/common/ValvesModal.svelte';
	import MentionList from '$lib/components/channel/MessageInput/MentionList.svelte';
	import EchoContextGauge from '$lib/components/echo/EchoContextGauge.svelte';
	import EchoEdgeEmbedding from '$lib/components/echo/EchoEdgeEmbedding.svelte';
	import Icon from '$lib/components/icons/Icon.svelte';
	import InputMenu from './InputMenu.svelte';
	import IntegrationsMenu from './IntegrationsMenu.svelte';
	import InputModal from './InputModal.svelte';
	import InputVariablesModal from './InputVariablesModal.svelte';
	import CommandSuggestionList from './CommandSuggestionList.svelte';
	import FilesOverlay from './FilesOverlay.svelte';
	import FileItem, { type ComposerFileEntry } from './FileItem.svelte';
	import ModelSelector from './ModelSelector.svelte';
	import VoiceRecording from './VoiceRecording.svelte';
	import CallOverlay from './CallOverlay.svelte';

	let {
		chatId = '', channelId = '',
		prompt = $bindable(''),
		files = $bindable<ComposerFileEntry[]>([]),
		selectedModels = $bindable<string[]>(['echo_orchestrator']),
		selectedToolIds = $bindable<string[]>([]),
		permissionMode = $bindable<ToolPermissionMode>('auto'),
		disabled = false, generating = false, placeholder,
		canTemporary = false, temporaryEnabled = false,
		canFork = false, forkDisabled = false,
		canCompact = false, compactDisabled = false,
		canSideChat = false,
		mentionOptions = { users: false, models: [], channels: [] },
		onSubmit, onStop, onTemporary, onFork, onCompact, onSideChat, onSettings
	}: {
		chatId?: string; channelId?: string; prompt?: string;
		files?: ComposerFileEntry[]; selectedModels?: string[]; selectedToolIds?: string[];
		permissionMode?: ToolPermissionMode; disabled?: boolean; generating?: boolean; placeholder?: string;
		canTemporary?: boolean; temporaryEnabled?: boolean; canFork?: boolean; forkDisabled?: boolean;
		canCompact?: boolean; compactDisabled?: boolean; canSideChat?: boolean;
		mentionOptions?: ChannelMentionCandidateOptions;
		onSubmit: (text: string, files: ComposerFileEntry[]) => void | Promise<string | void>;
		onStop?: () => void; onTemporary?: () => void; onFork?: () => void;
		onCompact?: () => void; onSideChat?: () => void; onSettings?: () => void;
	} = $props();

	let richInputRef = $state<ReturnType<typeof RichTextInput> | null>(null);
	let filesOverlayRef = $state<ReturnType<typeof FilesOverlay> | null>(null);
	let commandListRef = $state<ReturnType<typeof CommandSuggestionList> | null>(null);
	let mentionListRef = $state<ReturnType<typeof MentionList> | null>(null);
	let modelSelectorRef = $state<ReturnType<typeof ModelSelector> | null>(null);
	let fileInputEl = $state<HTMLInputElement | null>(null);

	let inputMenuOpen = $state(false);
	let integrationsOpen = $state(false);
	let expandedModalOpen = $state(false);
	let varsModalOpen = $state(false);
	let valvesModalOpen = $state(false);
	let valvesTargetType = $state<'tool' | 'function'>('tool');
	let valvesTargetId = $state('');
	let valvesUserMode = $state(true);
	let recording = $state(false);
	let showCallOverlay = $state(false);
	let dragging = $state(false);
	let dragDepth = 0;

	const uploadControllers = new Map<string, AbortController>();
	const slashMatch = $derived(prompt.match(/(?:^|\s)\/([^\s]*)$/)?.[1] ?? null);
	const mentionMatch = $derived(channelId ? (prompt.match(/(?:^|\s)[@#]([^\s]*)$/)?.[1] ?? null) : null);
	const promptVariables = $derived(
		Array.from(new Set(Array.from(prompt.matchAll(/\{\{([a-zA-Z0-9_]+)\}\}/g)).map((m) => m[1])))
	);
	const screenCaptureSupported = $derived(
		typeof navigator !== 'undefined' && Boolean(navigator.mediaDevices?.getDisplayMedia)
	);
	const fileUploadEnabled = $derived(
		(($config?.features as Record<string, unknown> | undefined)?.enable_file_upload ?? true) !== false
	);
	const hasUploading = $derived(files.some((f) => f.status === 'uploading' || f.status === 'processing'));
	const canSend = $derived(!disabled && !hasUploading && (prompt.trim().length > 0 || files.length > 0));

	export function refreshCognitiveMode(): void {
		void modelSelectorRef?.refreshCognitiveMode();
	}

	function patchFile(id: string, patch: Partial<ComposerFileEntry>) {
		files = files.map((f) => (f.id === id ? { ...f, ...patch } : f));
	}

	async function attachFiles(incoming: File[]) {
		if (!incoming.length) return;
		const normalized = filesOverlayRef ? await filesOverlayRef.normalizeFiles(incoming) : incoming;
		const token = getEchoToken();
		for (const file of normalized) {
			const localId = `f-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
			const isImage = file.type.startsWith('image/');
			files = [
				...files,
				{
					id: localId, name: file.name, type: isImage ? 'image' : 'file',
					mimeType: file.type, size: file.size, progress: 0, status: 'uploading',
					url: isImage ? URL.createObjectURL(file) : undefined, file
				}
			];
			const controller = new AbortController();
			uploadControllers.set(localId, controller);
			void uploadFileWithProgress(token, file, {
				process: true, chatId: chatId || undefined, signal: controller.signal,
				onProgress: (pct) => patchFile(localId, { progress: pct, status: 'uploading' }),
				onStatus: (status, error) =>
					patchFile(localId, {
						status: status === 'completed' ? 'uploaded' : status === 'failed' ? 'error' : 'processing',
						...(error ? { error } : {})
					})
			})
				.then((res) =>
					patchFile(localId, {
						serverId: res.id, progress: 100,
						status: res.data?.status === 'failed' ? 'error' : 'uploaded',
						error: res.data?.error
					})
				)
				.catch((err) => {
					if ((err as { name?: string })?.name === 'AbortError') return;
					const message = err instanceof Error ? err.message : String(err);
					patchFile(localId, { status: 'error', error: message });
					toast.error(message);
				})
				.finally(() => uploadControllers.delete(localId));
		}
	}

	function removeFile(id: string) {
		uploadControllers.get(id)?.abort();
		uploadControllers.delete(id);
		const target = files.find((f) => f.id === id);
		if (target?.url?.startsWith('blob:')) URL.revokeObjectURL(target.url);
		files = files.filter((f) => f.id !== id);
	}

	async function submit(): Promise<string | void> {
		if (!canSend) return;
		const text = prompt.trim();
		const attached = [...files];
		prompt = '';
		richInputRef?.setText('');
		files = [];
		return await onSubmit(text, attached);
	}

	function handleKeydown(event: KeyboardEvent) {
		if (mentionMatch !== null && mentionListRef?.handleKeydown(event)) return;
		if (slashMatch !== null && commandListRef?.handleKeydown(event)) return;
		if (event.key === 'Enter' && !event.isComposing) {
			const shouldSend = Boolean($settings?.ctrlEnterToSend)
				? (event.ctrlKey || event.metaKey) && !event.shiftKey
				: !event.shiftKey;
			if (shouldSend) { event.preventDefault(); void submit(); }
		}
	}

	function openValves(type: 'tool' | 'function', id: string, userValves = true) {
		valvesTargetType = type; valvesTargetId = id; valvesUserMode = userValves; valvesModalOpen = true;
	}

	onDestroy(() => {
		for (const controller of uploadControllers.values()) controller.abort();
		uploadControllers.clear();
		for (const f of files) if (f.url?.startsWith('blob:')) URL.revokeObjectURL(f.url);
	});
</script>

<FilesOverlay show={dragging} bind:this={filesOverlayRef} onFiles={(f) => void attachFiles(f)} />
<InputModal show={expandedModalOpen} bind:value={prompt} {placeholder} onSubmit={() => void submit()} />
<InputVariablesModal
	show={varsModalOpen}
	variables={promptVariables}
	onSave={(vals) => {
		let next = prompt;
		for (const [k, v] of Object.entries(vals)) next = next.replaceAll(`{{${k}}}`, v);
		prompt = next;
		richInputRef?.setText(next);
	}}
/>
<ValvesModal
	bind:show={valvesModalOpen} token={getEchoToken()} type={valvesTargetType}
	id={valvesTargetId} userValves={valvesUserMode}
	onSave={() => {
		if (valvesTargetType === 'function' && valvesTargetId === 'echo_orchestrator') {
			void modelSelectorRef?.refreshCognitiveMode();
		}
	}}
/>
<CallOverlay bind:show={showCallOverlay} onSubmitPrompt={(text) => onSubmit(text, [])} />

<div
	class="relative mx-auto w-full max-w-3xl" role="region"
	aria-label={$i18n.t('echo.chat.composer_label', { defaultValue: 'Message composer' })}
	ondragenter={(e) => { e.preventDefault(); dragDepth += 1; dragging = true; }}
	ondragover={(e) => e.preventDefault()}
	ondragleave={() => { dragDepth = Math.max(0, dragDepth - 1); if (dragDepth === 0) dragging = false; }}
	ondrop={(e) => {
		e.preventDefault(); dragDepth = 0; dragging = false;
		const dropped = Array.from(e.dataTransfer?.files ?? []);
		if (dropped.length > 0) void attachFiles(dropped);
	}}
>
	<input
		bind:this={fileInputEl} id="echo-composer-file-input" name="echo-composer-file-input"
		type="file" multiple class="hidden"
		onchange={(e) => {
			const input = e.currentTarget as HTMLInputElement;
			const selected = Array.from(input.files ?? []);
			input.value = '';
			if (selected.length > 0) void attachFiles(selected);
		}}
	/>

	{#if slashMatch !== null}
		<div class="absolute bottom-full left-0 z-40 mb-2">
			<CommandSuggestionList
				bind:this={commandListRef} query={slashMatch}
				{canTemporary} {temporaryEnabled} {canFork} {forkDisabled}
				{canCompact} {compactDisabled} {canSideChat}
				onCommand={(cmd) => {
					const base = prompt.replace(/\/[^\s]*$/, '');
					prompt = base; richInputRef?.setText(base);
					richInputRef?.insertMention({ id: cmd.id, label: cmd.label, char: '/' });
				}}
				onTemporary={onTemporary ? () => { prompt = ''; richInputRef?.setText(''); onTemporary(); } : undefined}
				onFork={onFork ? () => { prompt = ''; richInputRef?.setText(''); onFork(); } : undefined}
				onCompact={onCompact ? () => { prompt = ''; richInputRef?.setText(''); onCompact(); } : undefined}
				onSideChat={onSideChat ? () => { prompt = ''; richInputRef?.setText(''); onSideChat(); } : undefined}
				onSettings={onSettings ? () => { prompt = ''; richInputRef?.setText(''); onSettings(); } : undefined}
			/>
		</div>
	{:else if mentionMatch !== null && channelId}
		<div class="absolute bottom-full left-0 z-40 mb-2">
			<MentionList
				bind:this={mentionListRef} token={getEchoToken()} {channelId}
				active={true} query={mentionMatch} options={mentionOptions}
				onSelect={(item) => {
					const base = prompt.replace(/[@#][^\s]*$/, '');
					prompt = base; richInputRef?.setText(base);
					richInputRef?.insertMention({ id: item.attrs.id, label: item.attrs.label, char: item.attrs.mentionSuggestionChar });
				}}
			/>
		</div>
	{/if}

	<div class="echo-composer-container relative flex flex-1 flex-col rounded-3xl border border-gray-200/80 bg-white/90 px-2.5 pt-2 pb-1.5 shadow-lg backdrop-blur-sm transition focus-within:border-gray-300 dark:border-gray-800 dark:bg-gray-900/90 dark:focus-within:border-gray-700">
		{#if files.length > 0}
			<div class="mb-2 flex flex-wrap gap-1.5 px-1">
				{#each files as fileItem (fileItem.id)}<FileItem item={fileItem} onRemove={removeFile} />{/each}
			</div>
		{/if}

		{#if recording}
			<VoiceRecording
				bind:recording
				onConfirm={(text) => {
					if (!text) return;
					const next = prompt.trim() ? `${prompt.trim()} ${text}` : text;
					prompt = next; richInputRef?.setText(next);
				}}
			/>
		{:else}
			<div class="max-h-52 overflow-y-auto px-1.5 py-0.5">
				<RichTextInput
					bind:this={richInputRef} id="echo-composer-input" name="echo-composer-input"
					value={prompt} editable={!disabled}
					richText={Boolean($settings?.richTextInput ?? true)}
					showFormattingToolbar={Boolean($settings?.showFormattingToolbar ?? false)}
					messageInput={true} shiftEnter={!Boolean($settings?.ctrlEnterToSend)}
					placeholder={placeholder ?? $i18n.t('echo.chat.composer_placeholder', { defaultValue: 'Send a message…' })}
					onChange={({ md }) => (prompt = md)} onKeydown={handleKeydown}
					onPaste={(e) => void filesOverlayRef?.handleClipboardPaste(e)}
					onSubmit={() => void submit()}
				/>
			</div>
		{/if}

		<div class="echo-composer-bar mx-0.5 mt-1.5 mb-0.5 flex items-center justify-between gap-x-1.5 gap-y-1.5">
			<div class="echo-composer-left flex min-w-0 shrink items-center gap-0.5">
				<InputMenu bind:show={inputMenuOpen} {fileUploadEnabled} {screenCaptureSupported} onUploadFiles={() => fileInputEl?.click()} />
				<IntegrationsMenu
					bind:show={integrationsOpen} tools={$toolsStore} bind:selectedToolIds bind:permissionMode
					onOpenValves={(tid) => openValves('tool', tid, true)}
					onOpenOrchestratorValves={() => openValves('function', 'echo_orchestrator', true)}
				/>
				{#if promptVariables.length > 0}
					<button type="button" onclick={() => (varsModalOpen = true)} class="rounded-full px-2 py-1 text-[11px] font-medium text-indigo-600 hover:bg-indigo-500/10 dark:text-indigo-300">
						&#123;&#123;{promptVariables.length}&#125;&#125;
					</button>
				{/if}
				<button
					type="button"
					aria-label={$i18n.t('echo.composer.expanded_editor', { defaultValue: 'Expand editor' })}
					onclick={() => (expandedModalOpen = true)}
					class="flex size-8 items-center justify-center rounded-full text-gray-500 hover:bg-gray-100 hover:text-gray-900 dark:text-gray-400 dark:hover:bg-gray-800 dark:hover:text-gray-100"
				>
					<Icon name="panel-right" className="size-3.5" />
				</button>
			</div>

			<div class="echo-composer-hud mx-0.5 flex min-w-[136px] flex-1 items-center justify-end gap-1.5">
				<EchoContextGauge chatId={chatId || ''} />
				<EchoEdgeEmbedding />
			</div>

			<div class="echo-composer-right flex shrink-0 items-center gap-1">
				<div class="echo-composer-model-pill flex min-w-0 items-center">
					<ModelSelector bind:this={modelSelectorRef} bind:selectedModels {chatId} />
				</div>
				{#if !recording}
					<button
						type="button"
						aria-label={$i18n.t('echo.audio.voice_input', { defaultValue: 'Voice input' })}
						onclick={() => (recording = true)}
						class="flex size-8 items-center justify-center rounded-full text-gray-600 hover:bg-gray-100 hover:text-gray-900 dark:text-gray-300 dark:hover:bg-gray-800 dark:hover:text-gray-100"
					>
						<Icon name="sparkles" className="size-4" />
					</button>
				{/if}
				{#if generating && onStop}
					<button
						type="button"
						aria-label={$i18n.t('echo.side_chat.stop', { defaultValue: 'Stop' })}
						onclick={onStop}
						class="flex size-8 shrink-0 items-center justify-center rounded-full bg-gray-900 text-white hover:bg-black dark:bg-gray-100 dark:text-gray-900"
					>
						<span class="block size-2.5 rounded-[2px] bg-current"></span>
					</button>
				{:else}
					<button
						type="button" disabled={!canSend}
						aria-label={$i18n.t('echo.side_chat.send', { defaultValue: 'Send' })}
						onclick={() => void submit()}
						class="flex size-8 shrink-0 items-center justify-center rounded-full bg-gray-900 text-white transition hover:bg-black disabled:opacity-40 dark:bg-gray-100 dark:text-gray-900"
					>
						<Icon name="arrow-right" className="size-4 -rotate-90" />
					</button>
				{/if}
			</div>
		</div>
	</div>
</div>

<style>
	.echo-composer-container { container-type: inline-size; }
	@container (min-width: 520px) and (max-width: 639px) {
		.echo-composer-hud { min-width: 136px; }
		.echo-composer-hud :global(.echo-webgpu-label),
		.echo-composer-model-pill :global(.echo-model-active-name) { display: none; }
	}
	@container (max-width: 519px) {
		.echo-composer-bar { flex-wrap: wrap; }
		.echo-composer-hud {
			order: -1; flex: 1 1 100%; width: 100%; min-width: 0; margin-inline: 0;
			padding-bottom: 0.375rem; border-bottom: 1px solid rgb(156 163 175 / 0.16);
		}
		.echo-composer-left { flex: 1 1 0%; min-width: 0; }
		.echo-composer-model-pill { display: none; }
	}
</style>
