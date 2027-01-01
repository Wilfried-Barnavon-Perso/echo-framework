<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { beforeNavigate, goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import {
		createPrompt,
		getPromptById,
		getPromptHistory,
		getPromptTags,
		restorePromptVersion,
		updatePrompt,
		updatePromptAccess,
		type PromptHistoryEntry
	} from '$lib/apis/prompts';
	import TagSelector from './common/TagSelector.svelte';
	import VersionDiff from './common/VersionDiff.svelte';
	import AccessControlModal from './common/AccessControlModal.svelte';
	import type { AccessGrantItem } from './common/AccessControl.svelte';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');
	const SLUG_RE = /^[a-zA-Z0-9_-]+$/;

	let {
		promptId = null
	}: {
		promptId?: string | null;
	} = $props();

	let loading = $state(false);
	let saving = $state(false);
	let name = $state('');
	let command = $state('');
	let content = $state('');
	let commitMessage = $state('');
	let tags = $state<string[]>([]);
	let tagSuggestions = $state<string[]>([]);
	let accessGrants = $state<AccessGrantItem[]>([]);
	let activeVersionId = $state<string | null>(null);
	let history = $state<PromptHistoryEntry[]>([]);
	let selectedHistoryId = $state<string | null>(null);
	let showAccessModal = $state(false);
	let showHistory = $state(false);
	let initialSnapshot = $state('');
	let errorMsg = $state('');

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	const currentSnapshot = $derived(
		JSON.stringify({ name: name.trim(), command: command.trim(), content, tags })
	);
	const isDirty = $derived(Boolean(initialSnapshot) && currentSnapshot !== initialSnapshot);
	const slugValid = $derived(command.trim().length > 0 && SLUG_RE.test(command.trim()));

	const selectedHistory = $derived(
		history.find((h) => h.id === selectedHistoryId) ?? null
	);

	const normalizeGrants = (raw: unknown): AccessGrantItem[] =>
		(Array.isArray(raw) ? raw : [])
			.filter(
				(g): g is { principal_type: 'user' | 'anyone'; principal_id: string; permission: 'read' | 'write' } =>
					Boolean(g) &&
					(g.principal_type === 'user' || g.principal_type === 'anyone') &&
					typeof g.principal_id === 'string'
			)
			.map((g) => ({
				principal_type: g.principal_type,
				principal_id: g.principal_id,
				permission: g.permission === 'write' ? 'write' : 'read'
			}));

	const loadData = async () => {
		loading = true;
		errorMsg = '';
		try {
			const token = getToken();
			const tagsPromise = getPromptTags(token).catch(() => []);
			if (promptId) {
				const [prompt, hist, loadedTags] = await Promise.all([
					getPromptById(token, promptId),
					getPromptHistory(token, promptId, 0).catch(() => []),
					tagsPromise
				]);
				name = prompt.name ?? '';
				command = prompt.command ?? '';
				content = prompt.content ?? '';
				tags = Array.isArray(prompt.tags) ? [...prompt.tags] : [];
				accessGrants = normalizeGrants(prompt.access_grants);
				activeVersionId = prompt.version_id ?? null;
				history = hist;
				selectedHistoryId = hist[0]?.id ?? null;
				tagSuggestions = loadedTags;
			} else {
				tagSuggestions = await tagsPromise;
			}
			initialSnapshot = JSON.stringify({ name: name.trim(), command: command.trim(), content, tags });
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : $i18n.t('echo.common.error');
		} finally {
			loading = false;
		}
	};

	const save = async () => {
		errorMsg = '';
		if (!name.trim()) {
			errorMsg = $i18n.t('echo.prompts.name_required', { defaultValue: 'Name is required.' });
			return;
		}
		if (!slugValid) {
			errorMsg = $i18n.t('echo.prompts.slug_invalid', {
				defaultValue: 'Command must match /^[a-zA-Z0-9_-]+$/.'
			});
			return;
		}
		saving = true;
		try {
			const token = getToken();
			const payload = {
				name: name.trim(),
				command: command.trim(),
				content,
				tags,
				access_grants: accessGrants,
				commit_message: commitMessage.trim() || undefined,
				is_production: true
			};
			if (promptId) {
				const updated = await updatePrompt(token, promptId, payload);
				activeVersionId = updated.version_id ?? activeVersionId;
				commitMessage = '';
				initialSnapshot = JSON.stringify({ name: name.trim(), command: command.trim(), content, tags });
				history = await getPromptHistory(token, promptId, 0).catch(() => history);
				toast.success($i18n.t('echo.prompts.saved', { defaultValue: 'Prompt saved.' }));
			} else {
				const created = await createPrompt(token, payload);
				initialSnapshot = JSON.stringify({ name: name.trim(), command: command.trim(), content, tags });
				toast.success($i18n.t('echo.prompts.created', { defaultValue: 'Prompt created.' }));
				await goto(`/workspace/prompts/${encodeURIComponent(created.id)}`);
			}
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : $i18n.t('echo.common.error');
		} finally {
			saving = false;
		}
	};

	const handleRestore = async (versionId: string) => {
		if (!promptId) return;
		try {
			const token = getToken();
			await restorePromptVersion(token, promptId, versionId);
			await loadData();
			toast.success($i18n.t('echo.prompts.restored', { defaultValue: 'Version restored.' }));
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	const handleSaveAccess = async (grants: AccessGrantItem[]) => {
		accessGrants = grants;
		if (!promptId) return;
		try {
			await updatePromptAccess(getToken(), promptId, grants);
			toast.success($i18n.t('echo.access.updated', { defaultValue: 'Access updated.' }));
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	beforeNavigate(({ cancel }) => {
		if (!isDirty || saving) return;
		if (
			typeof window !== 'undefined' &&
			!window.confirm($i18n.t('echo.prompts.unsaved_confirm', { defaultValue: 'Discard unsaved changes?' }))
		) {
			cancel();
		}
	});

	onMount(() => {
		void loadData();
	});
</script>

<div class="mx-auto flex w-full max-w-4xl flex-col gap-4">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<div class="flex items-center gap-2">
			<a
				href="/workspace/prompts"
				class="rounded-lg border border-gray-200 px-2.5 py-1.5 text-xs hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
			>
				{$i18n.t('echo.prompts.back', { defaultValue: 'Back' })}
			</a>
			<h2 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
				{promptId
					? $i18n.t('echo.prompts.edit_title', { defaultValue: 'Edit prompt' })
					: $i18n.t('echo.prompts.create_title', { defaultValue: 'New prompt' })}
			</h2>
			{#if isDirty}
				<span class="rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-medium text-amber-800 dark:bg-amber-900/40 dark:text-amber-300">
					{$i18n.t('echo.prompts.unsaved', { defaultValue: 'Unsaved' })}
				</span>
			{/if}
		</div>

		<div class="flex items-center gap-2">
			<button
				type="button"
				onclick={() => (showAccessModal = true)}
				class="inline-flex items-center gap-1.5 rounded-lg border border-gray-200 px-2.5 py-1.5 text-xs hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
			>
				<Icon name="share" className="size-3.5" />
				<span>{$i18n.t('echo.access.title', { defaultValue: 'Access control' })}</span>
			</button>
			{#if promptId}
				<button
					type="button"
					onclick={() => (showHistory = !showHistory)}
					class="rounded-lg border border-gray-200 px-2.5 py-1.5 text-xs hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
				>
					{$i18n.t('echo.prompts.history', { defaultValue: 'History' })} ({history.length})
				</button>
			{/if}
		</div>
	</div>

	{#if loading}
		<p class="py-8 text-center text-xs text-gray-500">{$i18n.t('echo.common.loading')}</p>
	{:else}
		<form
			class="flex flex-col gap-4 rounded-2xl border border-gray-200 bg-white p-4 dark:border-gray-800 dark:bg-gray-900"
			onsubmit={(e) => {
				e.preventDefault();
				void save();
			}}
		>
			<div class="grid gap-3 sm:grid-cols-2">
				<label for="prompt-name" class="flex flex-col gap-1 text-xs">
					<span class="font-medium text-gray-700 dark:text-gray-300">
						{$i18n.t('echo.prompts.name_label', { defaultValue: 'Name' })}
					</span>
					<input
						id="prompt-name"
						name="prompt_name"
						type="text"
						bind:value={name}
						required
						class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-sm outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950"
					/>
				</label>

				<label for="prompt-command" class="flex flex-col gap-1 text-xs">
					<span class="font-medium text-gray-700 dark:text-gray-300">
						{$i18n.t('echo.prompts.command_label', { defaultValue: 'Command slug' })}
					</span>
					<div class="flex items-center">
						<span class="rounded-l-lg border border-r-0 border-gray-200 bg-gray-50 px-2 py-1.5 font-mono text-sm text-gray-500 dark:border-gray-700 dark:bg-gray-800">/</span>
						<input
							id="prompt-command"
							name="prompt_command"
							type="text"
							bind:value={command}
							required
							pattern="[a-zA-Z0-9_-]+"
							placeholder="my-prompt"
							class="min-w-0 flex-1 rounded-r-lg border border-gray-200 bg-white px-2.5 py-1.5 font-mono text-sm outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950"
						/>
					</div>
				</label>
			</div>

			<label for="prompt-content" class="flex flex-col gap-1 text-xs">
				<span class="font-medium text-gray-700 dark:text-gray-300">
					{$i18n.t('echo.prompts.content_label', { defaultValue: 'Prompt content' })}
				</span>
				<textarea
					id="prompt-content"
					name="prompt_content"
					rows={10}
					bind:value={content}
					class="rounded-lg border border-gray-200 bg-white px-3 py-2 font-mono text-xs leading-5 outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950"
				></textarea>
			</label>

			<div class="flex flex-col gap-1 text-xs">
				<span class="font-medium text-gray-700 dark:text-gray-300">
					{$i18n.t('echo.prompts.tags_label', { defaultValue: 'Tags' })}
				</span>
				<TagSelector bind:tags suggestions={tagSuggestions} idPrefix="prompt-tags" />
			</div>

			{#if promptId}
				<label for="prompt-commit-message" class="flex flex-col gap-1 text-xs">
					<span class="font-medium text-gray-700 dark:text-gray-300">
						{$i18n.t('echo.prompts.commit_label', { defaultValue: 'Version note (optional)' })}
					</span>
					<input
						id="prompt-commit-message"
						name="prompt_commit_message"
						type="text"
						bind:value={commitMessage}
						class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950"
					/>
				</label>
			{/if}

			{#if errorMsg}
				<p class="text-xs text-red-600 dark:text-red-400">{errorMsg}</p>
			{/if}

			<div class="flex justify-end gap-2">
				<button
					type="submit"
					disabled={saving || !slugValid}
					class="rounded-lg bg-gray-900 px-4 py-2 text-xs font-medium text-white hover:bg-black disabled:opacity-50 dark:bg-gray-100 dark:text-gray-900"
				>
					{saving ? $i18n.t('echo.common.loading') : $i18n.t('echo.common.save')}
				</button>
			</div>
		</form>

		{#if showHistory && promptId}
			<section class="flex flex-col gap-3 rounded-2xl border border-gray-200 bg-white p-4 dark:border-gray-800 dark:bg-gray-900">
				<h3 class="text-xs font-semibold text-gray-800 dark:text-gray-200">
					{$i18n.t('echo.prompts.history', { defaultValue: 'Version history' })}
				</h3>
				{#if history.length === 0}
					<p class="text-xs text-gray-500">{$i18n.t('echo.prompts.no_history', { defaultValue: 'No versions yet.' })}</p>
				{:else}
					<div class="grid gap-3 md:grid-cols-[16rem_1fr]">
						<ul class="flex max-h-96 flex-col gap-1 overflow-y-auto">
							{#each history as entry (entry.id)}
								<li>
									<button
										type="button"
										onclick={() => (selectedHistoryId = entry.id)}
										class="flex w-full flex-col gap-0.5 rounded-lg border px-2.5 py-2 text-left text-xs {selectedHistoryId === entry.id
											? 'border-gray-900 bg-gray-50 dark:border-gray-100 dark:bg-gray-800'
											: 'border-gray-200 hover:bg-gray-50 dark:border-gray-800 dark:hover:bg-gray-800/50'}"
									>
										<span class="truncate font-medium">
											{entry.commit_message || entry.id.slice(0, 8)}
										</span>
										<span class="flex items-center justify-between text-[11px] text-gray-500">
											<span>{new Date(entry.created_at * 1000).toLocaleString()}</span>
											{#if entry.id === activeVersionId}
												<span class="rounded bg-emerald-100 px-1 text-[10px] text-emerald-700 dark:bg-emerald-900/40 dark:text-emerald-300">
													{$i18n.t('echo.prompts.active_version', { defaultValue: 'Active' })}
												</span>
											{/if}
										</span>
									</button>
								</li>
							{/each}
						</ul>

						{#if selectedHistory}
							<div class="flex flex-col gap-2">
								<VersionDiff
									oldText={String(selectedHistory.snapshot?.content ?? '')}
									newText={content}
									oldLabel={selectedHistory.id.slice(0, 8)}
									newLabel={$i18n.t('echo.prompts.current_draft', { defaultValue: 'Current' })}
								/>
								{#if selectedHistory.id !== activeVersionId}
									<div class="flex justify-end">
										<button
											type="button"
											onclick={() => void handleRestore(selectedHistory.id)}
											class="rounded-lg border border-gray-300 px-3 py-1.5 text-xs font-medium hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
										>
											{$i18n.t('echo.prompts.restore_version', { defaultValue: 'Restore this version' })}
										</button>
									</div>
								{/if}
							</div>
						{/if}
					</div>
				{/if}
			</section>
		{/if}
	{/if}
</div>

<AccessControlModal
	bind:show={showAccessModal}
	bind:accessGrants
	title={$i18n.t('echo.access.title', { defaultValue: 'Access control' })}
	onSave={handleSaveAccess}
/>
