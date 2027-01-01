<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { toast } from 'svelte-sonner';
	import { getTaskConfig, updateTaskConfig, type TaskConfig } from '$lib/apis/tasks';
	import { getDefaultInterfaceSettings, updateDefaultInterfaceSettings } from '$lib/apis/admin';
	import type { EchoHostSettings } from '$lib/types';
	import InterfaceSettings from '$lib/components/settings/InterfaceSettings.svelte';
	import Visibility from './Visibility.svelte';
	import BannersEditor from './BannersEditor.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let taskConfig = $state<TaskConfig | null>(null);
	let defaultUi = $state<EchoHostSettings>({});
	let savingTasks = $state(false);
	let savingDefaults = $state(false);

	$effect(() => {
		const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
		void Promise.allSettled([getTaskConfig(token), getDefaultInterfaceSettings(token)]).then(
			([taskRes, uiRes]) => {
				if (taskRes.status === 'fulfilled') taskConfig = taskRes.value;
				if (uiRes.status === 'fulfilled') defaultUi = uiRes.value ?? {};
			}
		);
	});

	async function saveTasks() {
		if (!taskConfig) return;
		savingTasks = true;
		try {
			const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
			taskConfig = await updateTaskConfig(token, taskConfig);
			toast.success($i18n.t('echo.settings.saved', { defaultValue: 'Paramètres enregistrés.' }));
		} catch {
			toast.error($i18n.t('echo.settings.save_error', { defaultValue: 'Échec de l’enregistrement.' }));
		} finally {
			savingTasks = false;
		}
	}

	async function saveDefaults() {
		savingDefaults = true;
		try {
			const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
			defaultUi = await updateDefaultInterfaceSettings(token, defaultUi);
			toast.success($i18n.t('echo.settings.saved', { defaultValue: 'Paramètres enregistrés.' }));
		} catch {
			toast.error($i18n.t('echo.settings.save_error', { defaultValue: 'Échec de l’enregistrement.' }));
		} finally {
			savingDefaults = false;
		}
	}

	const TASK_TOGGLES = [
		{ key: 'ENABLE_TITLE_GENERATION', label: 'Génération de titres' },
		{ key: 'ENABLE_FOLLOW_UP_GENERATION', label: 'Suggestions de relance' },
		{ key: 'ENABLE_TAGS_GENERATION', label: 'Génération de tags' },
		{ key: 'ENABLE_AUTOCOMPLETE_GENERATION', label: 'Autocomplétion' },
		{ key: 'ENABLE_SEARCH_QUERY_GENERATION', label: 'Génération de requêtes web' },
		{ key: 'ENABLE_RETRIEVAL_QUERY_GENERATION', label: 'Génération de requêtes RAG' },
		{ key: 'ENABLE_VOICE_MODE_PROMPT', label: 'Prompt mode vocal' }
	] as const;
</script>

<div class="space-y-5 text-xs text-gray-800 dark:text-gray-200">
	<Visibility />
	<BannersEditor />

	{#if taskConfig}
		<section class="space-y-3 rounded-xl border border-gray-200/80 p-4 dark:border-gray-800">
			<div class="flex items-center justify-between gap-2">
				<h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
					{$i18n.t('echo.admin.tasks_title', { defaultValue: 'Tâches automatiques (tasks/config)' })}
				</h3>
				<button
					type="button"
					disabled={savingTasks}
					onclick={() => void saveTasks()}
					class="rounded-lg bg-gray-900 px-3 py-1 text-xs font-medium text-white hover:bg-black disabled:opacity-50 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
				>
					{$i18n.t('echo.settings.save', { defaultValue: 'Enregistrer' })}
				</button>
			</div>

			<div class="grid gap-2 sm:grid-cols-2">
				{#each TASK_TOGGLES as item (item.key)}
					{@const inputId = `admin-task-${item.key.toLowerCase()}`}
					<label for={inputId} class="flex cursor-pointer items-center justify-between gap-2">
						<span>{item.label}</span>
						<input
							id={inputId}
							name={item.key}
							type="checkbox"
							checked={Boolean(taskConfig[item.key])}
							onchange={(e) => {
								if (!taskConfig) return;
								taskConfig = {
									...taskConfig,
									[item.key]: (e.currentTarget as HTMLInputElement).checked
								};
							}}
							class="size-4 accent-gray-900 dark:accent-white"
						/>
					</label>
				{/each}
			</div>

			<div class="space-y-1 pt-2">
				<label for="admin-task-title-prompt" class="block font-medium">
					{$i18n.t('echo.admin.task_title_prompt', { defaultValue: 'Template de génération de titre' })}
				</label>
				<textarea
					id="admin-task-title-prompt"
					name="TITLE_GENERATION_PROMPT_TEMPLATE"
					rows="3"
					bind:value={taskConfig.TITLE_GENERATION_PROMPT_TEMPLATE}
					class="w-full rounded-lg border border-gray-200 bg-white p-2 font-mono text-[11px] outline-none dark:border-gray-700 dark:bg-gray-800"
				></textarea>
			</div>
		</section>
	{/if}

	<section class="space-y-3 rounded-xl border border-gray-200/80 p-4 dark:border-gray-800">
		<div class="flex items-center justify-between gap-2">
			<h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
				{$i18n.t('echo.admin.default_interface_title', { defaultValue: 'Préférences interface par défaut' })}
			</h3>
			<button
				type="button"
				disabled={savingDefaults}
				onclick={() => void saveDefaults()}
				class="rounded-lg bg-gray-900 px-3 py-1 text-xs font-medium text-white hover:bg-black disabled:opacity-50 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white"
			>
				{$i18n.t('echo.settings.save', { defaultValue: 'Enregistrer' })}
			</button>
		</div>
		<InterfaceSettings bind:values={defaultUi} prefix="admin-default-ui" />
	</section>
</div>
