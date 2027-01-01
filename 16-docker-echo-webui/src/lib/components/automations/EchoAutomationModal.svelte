<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.2 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { toast } from 'svelte-sonner';
	import {
		createAutomation,
		updateAutomation,
		type AutomationForm,
		type AutomationResponse,
		type AutomationTargetType
	} from '$lib/apis/automations';
	import { models } from '$lib/stores';
	import { folders } from '$lib/stores/folders';
	import { isFutureOnceDate, parseRrule } from '$lib/utils/schedule';
	import Icon from '$lib/components/icons/Icon.svelte';
	import ScheduleDropdown from './ScheduleDropdown.svelte';
	import DestinationDropdown from './DestinationDropdown.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	// DIP #4: contract matches EchoChannelMenu.svelte:658-664
	let {
		show = $bindable(false),
		automation = null,
		cloneFrom = null,
		defaultTargetType = 'chat',
		defaultChannelId = null,
		defaultChatId = null,
		defaultChatTitle = '',
		onsave
	}: {
		show?: boolean;
		automation?: AutomationResponse | null;
		cloneFrom?: AutomationResponse | null;
		defaultTargetType?: AutomationTargetType;
		defaultChannelId?: string | null;
		defaultChatId?: string | null;
		defaultChatTitle?: string;
		onsave?: (saved: AutomationResponse) => void;
	} = $props();

	let name = $state('');
	let prompt = $state('');
	let modelId = $state('echo_orchestrator');
	let rrule = $state('RRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0');
	let folderId = $state<string | null>(null);
	let targetType = $state<AutomationTargetType>('chat');
	let targetChatId = $state<string | null>(null);
	let targetChannelId = $state<string | null>(null);
	let targetChatTitle = $state('');
	let isActive = $state(true);
	let saving = $state(false);
	let errorMsg = $state('');

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	const availableModels = $derived.by(() => {
		const list = $models.filter((m) => !m.info?.meta?.hidden);
		if (!list.some((m) => m.id === 'echo_orchestrator')) {
			return [{ id: 'echo_orchestrator', name: 'echo_orchestrator' }, ...list];
		}
		return list;
	});

	$effect(() => {
		if (!show) return;
		const src = automation ?? cloneFrom;
		errorMsg = '';
		if (src) {
			name = cloneFrom && !automation ? `${src.name} (copy)` : src.name;
			prompt = String(src.data?.prompt ?? '');
			modelId = String(src.data?.model_id || 'echo_orchestrator');
			rrule = String(src.data?.rrule || 'RRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0');
			folderId = src.folder_id ?? null;
			const target = src.data?.target;
			targetType = (target?.type ?? 'chat') as AutomationTargetType;
			targetChatId = target?.chat_id ?? null;
			targetChannelId = target?.channel_id ?? null;
			targetChatTitle = src.target_chat_title ?? '';
			isActive = src.is_active ?? true;
		} else {
			name = '';
			prompt = '';
			modelId = 'echo_orchestrator';
			rrule = 'RRULE:FREQ=DAILY;BYHOUR=9;BYMINUTE=0';
			folderId = null;
			targetType = defaultTargetType;
			targetChatId = defaultChatId ?? null;
			targetChannelId = defaultChannelId ?? null;
			targetChatTitle = defaultChatTitle ?? '';
			isActive = true;
		}
	});

	const submit = async () => {
		errorMsg = '';
		if (!name.trim() || !prompt.trim()) {
			errorMsg = $i18n.t('echo.automations.fields_required', {
				defaultValue: 'Name and prompt are required.'
			});
			return;
		}
		const parsed = parseRrule(rrule);
		if (parsed.frequency === 'ONCE' && !isFutureOnceDate(parsed.onceDateTime)) {
			errorMsg = $i18n.t('echo.automations.once_must_be_future', {
				defaultValue: 'Date must be in the future.'
			});
			return;
		}
		if (targetType === 'existing_chat' && !targetChatId) {
			errorMsg = $i18n.t('echo.automations.chat_required', {
				defaultValue: 'Select a target chat.'
			});
			return;
		}
		if (targetType === 'channel' && !targetChannelId) {
			errorMsg = $i18n.t('echo.automations.channel_required', {
				defaultValue: 'Select a target channel.'
			});
			return;
		}

		const payload: AutomationForm = {
			name: name.trim(),
			folder_id: targetType === 'existing_chat' || targetType === 'channel' ? null : folderId,
			is_active: isActive,
			data: {
				prompt: prompt.trim(),
				model_id: modelId || 'echo_orchestrator',
				rrule,
				target: {
					type: targetType,
					chat_id: targetType === 'existing_chat' || targetType === 'persistent_chat' ? targetChatId : null,
					channel_id: targetType === 'channel' ? targetChannelId : null
				}
			}
		};

		saving = true;
		try {
			const token = getToken();
			const saved = automation
				? await updateAutomation(token, automation.id, payload)
				: await createAutomation(token, payload);
			toast.success(
				automation
					? $i18n.t('echo.automations.updated', { defaultValue: 'Automation updated.' })
					: $i18n.t('echo.automations.created', { defaultValue: 'Automation created.' })
			);
			show = false;
			onsave?.(saved);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : $i18n.t('echo.common.error');
		} finally {
			saving = false;
		}
	};
</script>

<svelte:window
	onkeydown={(e) => {
		if (show && e.key === 'Escape') show = false;
	}}
/>

{#if show}
	<div class="fixed inset-0 z-[160] flex items-center justify-center overflow-y-auto bg-black/50 p-4">
		<div
			role="dialog"
			aria-modal="true"
			aria-label={automation
				? $i18n.t('echo.automations.edit_title', { defaultValue: 'Edit automation' })
				: $i18n.t('echo.automations.create_title', { defaultValue: 'New automation' })}
			class="my-auto w-full max-w-xl rounded-2xl border border-gray-200 bg-white p-5 shadow-2xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="mb-4 flex items-center justify-between">
				<h2 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
					{automation
						? $i18n.t('echo.automations.edit_title', { defaultValue: 'Edit automation' })
						: $i18n.t('echo.automations.create_title', { defaultValue: 'New automation' })}
				</h2>
				<button
					type="button"
					aria-label={$i18n.t('echo.common.close')}
					onclick={() => (show = false)}
					class="rounded-lg p-1 text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<Icon name="x" className="size-4" />
				</button>
			</div>

			<form
				class="flex flex-col gap-3"
				onsubmit={(e) => {
					e.preventDefault();
					void submit();
				}}
			>
				<label for="auto-name" class="flex flex-col gap-1 text-xs">
					<span class="font-medium text-gray-700 dark:text-gray-300">
						{$i18n.t('echo.automations.name_label', { defaultValue: 'Name' })}
					</span>
					<input
						id="auto-name"
						name="automation_name"
						type="text"
						bind:value={name}
						required
						class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-sm outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950"
					/>
				</label>

				<label for="auto-prompt" class="flex flex-col gap-1 text-xs">
					<span class="font-medium text-gray-700 dark:text-gray-300">
						{$i18n.t('echo.automations.prompt_label', { defaultValue: 'Prompt' })}
					</span>
					<textarea
						id="auto-prompt"
						name="automation_prompt"
						rows={4}
						bind:value={prompt}
						required
						class="rounded-lg border border-gray-200 bg-white px-2.5 py-2 text-xs outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950"
					></textarea>
				</label>

				<div class="grid gap-3 sm:grid-cols-2">
					<label for="auto-model" class="flex flex-col gap-1 text-xs">
						<span class="font-medium text-gray-700 dark:text-gray-300">
							{$i18n.t('echo.automations.model_label', { defaultValue: 'Model' })}
						</span>
						<select
							id="auto-model"
							name="automation_model_id"
							bind:value={modelId}
							class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs dark:border-gray-700 dark:bg-gray-950"
						>
							{#each availableModels as model (model.id)}
								<option value={model.id}>{model.name || model.id}</option>
							{/each}
						</select>
					</label>

					<label for="auto-folder" class="flex flex-col gap-1 text-xs">
						<span class="font-medium text-gray-700 dark:text-gray-300">
							{$i18n.t('echo.automations.folder_label', { defaultValue: 'Folder' })}
						</span>
						<select
							id="auto-folder"
							name="automation_folder_id"
							disabled={targetType === 'existing_chat' || targetType === 'channel'}
							value={folderId ?? ''}
							onchange={(e) => (folderId = (e.currentTarget as HTMLSelectElement).value || null)}
							class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs disabled:opacity-50 dark:border-gray-700 dark:bg-gray-950"
						>
							<option value="">—</option>
							{#each $folders as folder (folder.id)}
								<option value={folder.id}>{folder.name}</option>
							{/each}
						</select>
					</label>
				</div>

				<ScheduleDropdown bind:rrule idPrefix="auto-modal-schedule" />

				<DestinationDropdown
					bind:targetType
					bind:chatId={targetChatId}
					bind:channelId={targetChannelId}
					bind:chatTitle={targetChatTitle}
					idPrefix="auto-modal-dest"
				/>

				<label for="auto-active" class="inline-flex cursor-pointer items-center gap-2 text-xs">
					<input
						id="auto-active"
						name="automation_active"
						type="checkbox"
						bind:checked={isActive}
						class="size-4 rounded border-gray-300 accent-gray-900 dark:border-gray-600 dark:accent-white"
					/>
					<span>{$i18n.t('echo.automations.active_label', { defaultValue: 'Active' })}</span>
				</label>

				{#if errorMsg}
					<p class="text-xs text-red-600 dark:text-red-400">{errorMsg}</p>
				{/if}

				<div class="flex justify-end gap-2 pt-2">
					<button
						type="button"
						onclick={() => (show = false)}
						class="rounded-lg border border-gray-200 px-3 py-1.5 text-xs hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
					>
						{$i18n.t('echo.common.cancel')}
					</button>
					<button
						type="submit"
						disabled={saving}
						class="rounded-lg bg-gray-900 px-4 py-1.5 text-xs font-medium text-white hover:bg-black disabled:opacity-50 dark:bg-gray-100 dark:text-gray-900"
					>
						{saving ? $i18n.t('echo.common.loading') : $i18n.t('echo.common.save')}
					</button>
				</div>
			</form>
		</div>
	</div>
{/if}
