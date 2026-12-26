<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';
	import { workspaceCounts } from '$lib/stores';
	import EchoSpinner from '$lib/components/echo/ui/EchoSpinner.svelte';
	import EchoConfirmDialog from '$lib/components/echo/ui/EchoConfirmDialog.svelte';
	import {
		listEchoMetaArtifacts,
		createEchoMetaArtifact,
		updateEchoMetaArtifact,
		promoteEchoMetaArtifact,
		deleteEchoMetaArtifact,
		type EchoMetaArtifactItem,
		type EchoMetaArtifactsResponse
	} from '$lib/apis/echo';

	type MetaTab = 'all' | 'pacp' | 'prac' | 'styles';
	type MetaArtifactName = 'alignment_profile' | 'learning_hypotheses' | 'writing_styles';
	type MetaCountKey = 'pacp' | 'prac' | 'styles';

	interface ArtifactCategoryMeta {
		name: MetaArtifactName;
		tab: Exclude<MetaTab, 'all'>;
		countKey: MetaCountKey;
		labelKey: string;
		tabActiveClass: string;
		textClass: string;
		idPlaceholderKey: string;
		summaryPlaceholderKey: string;
	}

	const ARTIFACT_CATEGORIES: ArtifactCategoryMeta[] = [
		{
			name: 'alignment_profile',
			tab: 'pacp',
			countKey: 'pacp',
			labelKey: 'echo.meta.cat_preferences',
			tabActiveClass: 'bg-blue-600 text-white',
			textClass: 'text-blue-500',
			idPlaceholderKey: 'echo.meta.field_id_placeholder',
			summaryPlaceholderKey: 'echo.meta.field_summary_placeholder'
		},
		{
			name: 'learning_hypotheses',
			tab: 'prac',
			countKey: 'prac',
			labelKey: 'echo.meta.cat_learnings',
			tabActiveClass: 'bg-purple-600 text-white',
			textClass: 'text-purple-500',
			idPlaceholderKey: 'echo.meta.field_id_placeholder_learning',
			summaryPlaceholderKey: 'echo.meta.field_summary_placeholder_learning'
		},
		{
			name: 'writing_styles',
			tab: 'styles',
			countKey: 'styles',
			labelKey: 'echo.meta.cat_styles',
			tabActiveClass: 'bg-emerald-600 text-white',
			textClass: 'text-emerald-600 dark:text-emerald-400',
			idPlaceholderKey: 'echo.meta.field_id_placeholder_style',
			summaryPlaceholderKey: 'echo.meta.field_summary_placeholder_style'
		}
	];

	const CATEGORY_BY_NAME: Record<string, ArtifactCategoryMeta> = Object.fromEntries(
		ARTIFACT_CATEGORIES.map((cat) => [cat.name, cat])
	);
	const CATEGORY_BY_TAB: Record<string, ArtifactCategoryMeta> = Object.fromEntries(
		ARTIFACT_CATEGORIES.map((cat) => [cat.tab, cat])
	);

	let items: EchoMetaArtifactItem[] = [];
	let loading = true;
	let counts = { pacp: 0, prac: 0, styles: 0, axioms: 0 };

	// Filtres
	let activeTab: MetaTab = 'all';
	let onlyLevel5 = false;
	let selectedImportance: number | null = null;
	let query = '';
	let selectedTag = '';

	// Modale Édition / Création
	let showModal = false;
	let modalMode: 'create' | 'edit' = 'create';
	let formMemoryId = '';
	let formArtifactName = 'alignment_profile';
	let formSummary = '';
	let formImportance = 3;
	let formTagsInput = '';
	let isSaving = false;

	const i18n: Writable<i18nType> = getContext('i18n');

	const IMPORTANCE_LABELS: Record<number, { labelKey: string; color: string; bg: string }> = {
		1: { labelKey: 'echo.meta.importance_1', color: 'text-gray-500', bg: 'bg-gray-100 dark:bg-gray-800' },
		2: { labelKey: 'echo.meta.importance_2', color: 'text-blue-500', bg: 'bg-blue-50 dark:bg-blue-950/40' },
		3: { labelKey: 'echo.meta.importance_3', color: 'text-emerald-500', bg: 'bg-emerald-50 dark:bg-emerald-950/40' },
		4: { labelKey: 'echo.meta.importance_4', color: 'text-purple-500', bg: 'bg-purple-50 dark:bg-purple-950/40' },
		5: {
			labelKey: 'echo.meta.importance_5',
			color: 'text-amber-500 dark:text-amber-400 font-bold',
			bg: 'bg-amber-50 dark:bg-amber-950/50 border border-amber-300 dark:border-amber-700/60'
		}
	};

	const categoryLabel = (artifactName: string): string =>
		$i18n.t((CATEGORY_BY_NAME[artifactName] || ARTIFACT_CATEGORIES[0]).labelKey);

	const categoryTextClass = (artifactName: string): string =>
		(CATEGORY_BY_NAME[artifactName] || ARTIFACT_CATEGORIES[0]).textClass;

	$: selectedCategoryMeta = CATEGORY_BY_NAME[formArtifactName] || ARTIFACT_CATEGORIES[0];

	const loadArtifacts = async () => {
		loading = true;
		try {
			const artName = activeTab === 'all' ? undefined : CATEGORY_BY_TAB[activeTab]?.name;

			const impFilter = onlyLevel5
				? 5
				: selectedImportance !== null
					? selectedImportance
					: undefined;

			const res: EchoMetaArtifactsResponse = await listEchoMetaArtifacts(localStorage.token || '', {
				artifact_name: artName,
				importance: impFilter,
				tag: selectedTag.trim() || undefined,
				q: query.trim() || undefined
			});
			items = res.items || [];
			counts = res.counts || { pacp: 0, prac: 0, styles: 0, axioms: 0 };
			workspaceCounts.update((wc) => ({
				...wc,
				metaArtifacts: (counts.pacp || 0) + (counts.prac || 0) + (counts.styles || 0)
			}));
		} catch (err: any) {
			toast.error(err.message || $i18n.t('echo.meta.load_error'));
		} finally {
			loading = false;
		}
	};

	const openCreateModal = () => {
		modalMode = 'create';
		formMemoryId = '';
		formArtifactName = (activeTab !== 'all' && CATEGORY_BY_TAB[activeTab]?.name) || 'alignment_profile';
		formSummary = '';
		formImportance = onlyLevel5 ? 5 : 3;
		formTagsInput = '';
		showModal = true;
	};

	const openEditModal = (item: EchoMetaArtifactItem) => {
		modalMode = 'edit';
		formMemoryId = item.memory_id;
		formArtifactName = item.artifact_name;
		formSummary = item.summary;
		formImportance = item.memory_importance;
		formTagsInput = (item.tags || []).join(', ');
		showModal = true;
	};

	const closeModal = () => {
		if (isSaving) return;
		showModal = false;
	};

	const handleSave = async () => {
		if (!formSummary.trim()) {
			toast.error($i18n.t('echo.meta.content_required'));
			return;
		}

		isSaving = true;
		const parsedTags = formTagsInput
			.split(',')
			.map((t) => t.trim())
			.filter((t) => t.length > 0);

		try {
			if (modalMode === 'create') {
				await createEchoMetaArtifact(localStorage.token || '', {
					memory_id: formMemoryId.trim() || undefined,
					summary: formSummary.trim(),
					artifact_name: formArtifactName,
					memory_importance: formImportance,
					tags: parsedTags
				});
				toast.success($i18n.t('echo.meta.create_success'));
			} else {
				await updateEchoMetaArtifact(localStorage.token || '', formMemoryId, {
					summary: formSummary.trim(),
					artifact_name: formArtifactName,
					memory_importance: formImportance,
					tags: parsedTags
				});
				toast.success($i18n.t('echo.meta.update_success'));
			}
			showModal = false;
			await loadArtifacts();
		} catch (err: any) {
			toast.error(err.message || $i18n.t('echo.meta.save_error'));
		} finally {
			isSaving = false;
		}
	};

	const handlePromote = async (item: EchoMetaArtifactItem) => {
		try {
			await promoteEchoMetaArtifact(localStorage.token || '', item.memory_id);
			toast.success($i18n.t('echo.meta.promote_success', { id: item.memory_id }));
			await loadArtifacts();
		} catch (err: any) {
			toast.error(err.message || $i18n.t('echo.meta.promote_error'));
		}
	};

	let showDeleteConfirm = false;
	let deleteTarget: EchoMetaArtifactItem | null = null;

	const handleDelete = (item: EchoMetaArtifactItem) => {
		deleteTarget = item;
		showDeleteConfirm = true;
	};

	const confirmDelete = async () => {
		const item = deleteTarget;
		if (!item) return;

		try {
			await deleteEchoMetaArtifact(localStorage.token || '', item.memory_id);
			toast.success($i18n.t('echo.meta.delete_success'));
			await loadArtifacts();
		} catch (err: any) {
			toast.error(err.message || $i18n.t('echo.meta.delete_error'));
		} finally {
			deleteTarget = null;
		}
	};

	const setTab = (tab: MetaTab) => {
		activeTab = tab;
		loadArtifacts();
	};

	const toggleOnlyLevel5 = () => {
		onlyLevel5 = !onlyLevel5;
		loadArtifacts();
	};

	const formatTimestamp = (ts: number) => {
		if (!ts) return $i18n.t('echo.meta.unknown_date');
		try {
			const d = new Date(ts * 1000);
			return d.toLocaleString($i18n.language || undefined, {
				day: '2-digit',
				month: '2-digit',
				year: 'numeric',
				hour: '2-digit',
				minute: '2-digit'
			});
		} catch {
			return String(ts);
		}
	};

	onMount(() => {
		loadArtifacts();
	});
</script>

<div class="flex flex-col w-full h-full p-4 md:p-6 space-y-6">
	<!-- En-tête -->
	<div class="flex flex-col md:flex-row md:items-center justify-between gap-4">
		<div>
			<h1 class="text-2xl font-bold tracking-tight text-gray-900 dark:text-gray-100">
				{$i18n.t('echo.meta.title')}
			</h1>
			<p class="text-sm text-gray-500 dark:text-gray-400 mt-1">
				{$i18n.t('echo.meta.subtitle')}
			</p>
		</div>

		<div class="flex items-center gap-3">
			<button
				type="button"
				class="inline-flex items-center px-4 py-2 text-sm font-medium rounded-xl text-white bg-blue-600 hover:bg-blue-700 active:bg-blue-800 transition shadow-sm"
				on:click={openCreateModal}
			>
				<svg class="w-4 h-4 mr-2" fill="none" stroke="currentColor" viewBox="0 0 24 24">
					<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 4v16m8-8H4" />
				</svg>
				{$i18n.t('echo.meta.new_entry')}
			</button>
		</div>
	</div>

	<!-- Onglets de catégorie + filtre Règles absolues cumulable -->
	<div class="flex flex-wrap items-center justify-between gap-2 border-b border-gray-200 dark:border-gray-800 pb-3">
		<div class="flex flex-wrap items-center gap-2">
			<button
				type="button"
				class="px-3.5 py-1.5 text-sm font-medium rounded-xl transition {activeTab === 'all'
					? 'bg-gray-900 text-white dark:bg-white dark:text-gray-900'
					: 'text-gray-600 dark:text-gray-400 hover:bg-gray-100 dark:hover:bg-gray-800'}"
				on:click={() => setTab('all')}
			>
				{$i18n.t('echo.meta.tab_all')}
			</button>
			{#each ARTIFACT_CATEGORIES as cat}
				<button
					type="button"
					class="inline-flex items-center gap-1.5 px-3.5 py-1.5 text-sm font-medium rounded-xl transition {activeTab === cat.tab
						? cat.tabActiveClass
						: 'text-gray-600 dark:text-gray-400 hover:bg-gray-100 dark:hover:bg-gray-800'}"
					on:click={() => setTab(cat.tab)}
				>
					<span>{$i18n.t(cat.labelKey)}</span>
					<span class="px-1.5 py-0.2 text-xs rounded-full bg-white/20 dark:bg-white/10">{counts[cat.countKey]}</span>
				</button>
			{/each}
		</div>

		<button
			type="button"
			aria-pressed={onlyLevel5}
			class="inline-flex items-center gap-1.5 px-3.5 py-1.5 text-sm font-medium rounded-xl border transition {onlyLevel5
				? 'bg-amber-600 border-amber-600 text-white font-semibold'
				: 'border-amber-500/30 text-amber-600 dark:text-amber-400 hover:bg-amber-50 dark:hover:bg-amber-950/30'}"
			on:click={toggleOnlyLevel5}
		>
			<span>★ {$i18n.t('echo.meta.axioms_filter')}</span>
			<span class="px-1.5 py-0.2 text-xs rounded-full {onlyLevel5 ? 'bg-white/20' : 'bg-amber-500/15'}">{counts.axioms}</span>
		</button>
	</div>

	<!-- Barre de Recherche et Filtres -->
	<div class="flex flex-col md:flex-row items-center gap-3">
		<div class="relative flex-1 w-full">
			<div class="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none text-gray-400">
				<svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
					<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z" />
				</svg>
			</div>
			<input
				type="text"
				bind:value={query}
				on:keydown={(e) => e.key === 'Enter' && loadArtifacts()}
				placeholder={$i18n.t('echo.meta.search_placeholder')}
				class="w-full pl-9 pr-4 py-2 text-sm rounded-xl bg-gray-50 dark:bg-gray-850 border border-gray-200 dark:border-gray-800 text-gray-900 dark:text-gray-100 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-blue-500/50"
			/>
		</div>

		<!-- Filtre par Importance -->
		<select
			bind:value={selectedImportance}
			on:change={loadArtifacts}
			disabled={onlyLevel5}
			class="px-3 py-2 text-sm rounded-xl bg-gray-50 dark:bg-gray-850 border border-gray-200 dark:border-gray-800 text-gray-900 dark:text-gray-100 disabled:opacity-50 focus:outline-none focus:ring-2 focus:ring-blue-500/50"
		>
			<option value={null}>{$i18n.t('echo.meta.all_importances')}</option>
			<option value={1}>{$i18n.t('echo.meta.importance_1')}</option>
			<option value={2}>{$i18n.t('echo.meta.importance_2')}</option>
			<option value={3}>{$i18n.t('echo.meta.importance_3')}</option>
			<option value={4}>{$i18n.t('echo.meta.importance_4')}</option>
			<option value={5}>{$i18n.t('echo.meta.importance_5')}</option>
		</select>

		<button
			type="button"
			class="px-4 py-2 text-sm font-medium rounded-xl text-gray-700 dark:text-gray-300 bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700 transition"
			on:click={loadArtifacts}
		>
			{$i18n.t('echo.meta.filter_button')}
		</button>
	</div>

	<!-- Contenu : Liste ou Chargement -->
	{#if loading}
		<div class="flex flex-col items-center justify-center flex-1 py-16">
			<EchoSpinner className="size-8 text-purple-500" />
			<p class="text-sm text-gray-500 dark:text-gray-400 mt-3">{$i18n.t('echo.meta.loading')}</p>
		</div>
	{:else if items.length === 0}
		<div class="flex flex-col items-center justify-center flex-1 py-16 border-2 border-dashed border-gray-200 dark:border-gray-800 rounded-2xl text-center p-6">
			<div class="p-3 bg-gray-100 dark:bg-gray-850 rounded-2xl text-gray-400 mb-3">
				<svg class="w-8 h-8" fill="none" stroke="currentColor" viewBox="0 0 24 24">
					<path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M9.813 15.904L9 18.75l-.813-2.846a4.5 4.5 0 00-3.09-3.09L2.25 12l2.846-.813a4.5 4.5 0 003.09-3.09L9 5.25l.813 2.846a4.5 4.5 0 003.09 3.09L15.75 12l-2.846.813a4.5 4.5 0 00-3.09 3.09zM18.259 8.715L18 9.75l-.259-1.035a3.375 3.375 0 00-2.455-2.456L14.25 6l1.036-.259a3.375 3.375 0 002.455-2.456L18 2.25l.259 1.035a3.375 3.375 0 002.456 2.456L21.75 6l-1.035.259a3.375 3.375 0 00-2.456 2.456zM16.894 20.567L16.5 21.75l-.394-1.183a2.25 2.25 0 00-1.423-1.423L13.5 18.75l1.183-.394a2.25 2.25 0 001.423-1.423l.394-1.183.394 1.183a2.25 2.25 0 001.423 1.423l1.183.394-1.183.394a2.25 2.25 0 00-1.423 1.423z" />
				</svg>
			</div>
			<h3 class="text-base font-semibold text-gray-900 dark:text-gray-100">{$i18n.t('echo.meta.empty_title')}</h3>
			<p class="text-sm text-gray-500 dark:text-gray-400 mt-1 max-w-sm">
				{query || selectedImportance || onlyLevel5
					? $i18n.t('echo.meta.empty_filtered')
					: $i18n.t('echo.meta.empty_view')}
			</p>
			{#if !query && !onlyLevel5}
				<button
					type="button"
					class="mt-4 px-4 py-2 text-sm font-medium rounded-xl text-blue-600 bg-blue-50 hover:bg-blue-100 dark:bg-blue-500/10 dark:hover:bg-blue-500/20 dark:text-blue-400 transition"
					on:click={openCreateModal}
				>
					{$i18n.t('echo.meta.new_entry')}
				</button>
			{/if}
		</div>
	{:else}
		<div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
			{#each items as item (item.id || item.memory_id)}
				<div class="flex flex-col justify-between p-5 rounded-2xl bg-white dark:bg-gray-850 border shadow-sm transition {item.memory_importance === 5 ? 'border-amber-400/60 dark:border-amber-600/60 shadow-amber-500/5' : 'border-gray-200 dark:border-gray-800 hover:border-gray-300 dark:hover:border-gray-700'}">
					<div class="space-y-3">
						<!-- En-tête Carte -->
						<div class="flex items-start justify-between gap-2">
							<span class="inline-flex px-2 py-0.5 text-xs font-mono rounded-md bg-gray-100 dark:bg-gray-800 text-gray-600 dark:text-gray-400 border border-gray-200 dark:border-gray-700 line-clamp-1">
								{item.memory_id}
							</span>
							<span class="inline-flex px-2 py-0.5 text-xs rounded-full {IMPORTANCE_LABELS[item.memory_importance]?.bg} {IMPORTANCE_LABELS[item.memory_importance]?.color}">
								{IMPORTANCE_LABELS[item.memory_importance]
									? $i18n.t(IMPORTANCE_LABELS[item.memory_importance].labelKey)
									: item.memory_importance}
							</span>
						</div>

						<!-- Catégorie -->
						<div class="text-xs font-semibold {categoryTextClass(item.artifact_name)}">
							{categoryLabel(item.artifact_name)}
						</div>

						<!-- Contenu -->
						<p class="text-sm text-gray-800 dark:text-gray-200 font-normal leading-relaxed">
							{item.summary}
						</p>

						<!-- Tags -->
						{#if item.tags && item.tags.length > 0}
							<div class="flex flex-wrap gap-1 pt-1">
								{#each item.tags as tag}
									<span class="px-1.5 py-0.5 text-[10px] font-medium rounded-md bg-gray-100 dark:bg-gray-800 text-gray-600 dark:text-gray-400">
										#{tag}
									</span>
								{/each}
							</div>
						{/if}
					</div>

					<!-- Horodatage & Actions -->
					<div class="flex items-center justify-between pt-4 mt-4 border-t border-gray-100 dark:border-gray-800 text-xs text-gray-400">
						<span>{formatTimestamp(item.timestamp)}</span>

						<div class="flex items-center gap-1.5">
							{#if item.memory_importance < 5}
								<button
									type="button"
									title={$i18n.t('echo.meta.promote_title')}
									class="px-2 py-1 text-xs font-medium rounded-lg text-amber-600 hover:bg-amber-50 dark:hover:bg-amber-950/40 transition"
									on:click={() => handlePromote(item)}
								>
									★ {$i18n.t('echo.meta.promote_button')}
								</button>
							{/if}
							<button
								type="button"
								class="px-2 py-1 text-xs font-medium rounded-lg text-gray-700 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-800 transition"
								on:click={() => openEditModal(item)}
							>
								{$i18n.t('echo.meta.edit_button')}
							</button>
							<button
								type="button"
								class="px-2 py-1 text-xs font-medium rounded-lg text-red-600 hover:bg-red-50 dark:hover:bg-red-500/10 transition"
								on:click={() => handleDelete(item)}
							>
								{$i18n.t('echo.common.delete')}
							</button>
						</div>
					</div>
				</div>
			{/each}
		</div>
	{/if}
</div>

<!-- Modale Création / Édition -->
{#if showModal}
	<div class="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/50 backdrop-blur-sm">
		<div class="flex flex-col w-full max-w-lg bg-white dark:bg-gray-900 rounded-2xl shadow-xl border border-gray-200 dark:border-gray-800 overflow-hidden">
			<!-- Header Modale -->
			<div class="flex items-center justify-between px-6 py-4 border-b border-gray-100 dark:border-gray-800">
				<h3 class="text-lg font-bold text-gray-900 dark:text-gray-100">
					{modalMode === 'create'
						? $i18n.t('echo.meta.new_entry')
						: $i18n.t('echo.meta.modal_edit_title', { id: formMemoryId })}
				</h3>
				<button
					type="button"
					aria-label={$i18n.t('echo.common.close')}
					class="p-1 rounded-lg text-gray-400 hover:text-gray-500 dark:hover:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-800"
					on:click={closeModal}
				>
					<svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
						<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
					</svg>
				</button>
			</div>

			<!-- Formulaire Modale -->
			<div class="p-6 space-y-4">
				<div>
					<label for="meta-id-input" class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">
						{$i18n.t('echo.meta.field_id_label')}
					</label>
					<input
						id="meta-id-input"
						type="text"
						bind:value={formMemoryId}
						disabled={modalMode === 'edit'}
						placeholder={$i18n.t(selectedCategoryMeta.idPlaceholderKey)}
						class="w-full px-3 py-2 text-sm rounded-xl bg-gray-50 dark:bg-gray-850 border border-gray-200 dark:border-gray-800 text-gray-900 dark:text-gray-100 disabled:opacity-60 focus:outline-none focus:ring-2 focus:ring-blue-500/50"
					/>
				</div>

				<div>
					<label for="meta-type-select" class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">
						{$i18n.t('echo.meta.field_category_label')}
					</label>
					<select
						id="meta-type-select"
						bind:value={formArtifactName}
						class="w-full px-3 py-2 text-sm rounded-xl bg-gray-50 dark:bg-gray-850 border border-gray-200 dark:border-gray-800 text-gray-900 dark:text-gray-100 focus:outline-none focus:ring-2 focus:ring-blue-500/50"
					>
						{#each ARTIFACT_CATEGORIES as cat}
							<option value={cat.name}>{$i18n.t(cat.labelKey)}</option>
						{/each}
					</select>
				</div>

				<div>
					<label for="meta-imp-select" class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">
						{$i18n.t('echo.meta.field_importance_label')}
					</label>
					<select
						id="meta-imp-select"
						bind:value={formImportance}
						class="w-full px-3 py-2 text-sm rounded-xl bg-gray-50 dark:bg-gray-850 border border-gray-200 dark:border-gray-800 text-gray-900 dark:text-gray-100 focus:outline-none focus:ring-2 focus:ring-blue-500/50"
					>
						<option value={1}>{$i18n.t('echo.meta.importance_opt_1')}</option>
						<option value={2}>{$i18n.t('echo.meta.importance_opt_2')}</option>
						<option value={3}>{$i18n.t('echo.meta.importance_opt_3')}</option>
						<option value={4}>{$i18n.t('echo.meta.importance_opt_4')}</option>
						<option value={5}>{$i18n.t('echo.meta.importance_opt_5')}</option>
					</select>
				</div>

				<div>
					<label for="meta-summary-input" class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">
						{$i18n.t('echo.meta.field_summary_label')}
					</label>
					<textarea
						id="meta-summary-input"
						bind:value={formSummary}
						rows="4"
						placeholder={$i18n.t(selectedCategoryMeta.summaryPlaceholderKey)}
						class="w-full px-3 py-2 text-sm rounded-xl bg-gray-50 dark:bg-gray-850 border border-gray-200 dark:border-gray-800 text-gray-900 dark:text-gray-100 focus:outline-none focus:ring-2 focus:ring-blue-500/50"
					></textarea>
				</div>

				<div>
					<label for="meta-tags-input" class="block text-xs font-medium text-gray-700 dark:text-gray-300 mb-1">
						{$i18n.t('echo.meta.field_tags_label')}
					</label>
					<input
						id="meta-tags-input"
						type="text"
						bind:value={formTagsInput}
						placeholder={$i18n.t('echo.meta.field_tags_placeholder')}
						class="w-full px-3 py-2 text-sm rounded-xl bg-gray-50 dark:bg-gray-850 border border-gray-200 dark:border-gray-800 text-gray-900 dark:text-gray-100 focus:outline-none focus:ring-2 focus:ring-blue-500/50"
					/>
				</div>
			</div>

			<!-- Footer Modale -->
			<div class="flex items-center justify-end gap-3 px-6 py-4 border-t border-gray-100 dark:border-gray-800 bg-gray-50/50 dark:bg-gray-850/50">
				<button
					type="button"
					class="px-4 py-2 text-sm font-medium rounded-xl text-gray-700 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-800 transition"
					on:click={closeModal}
					disabled={isSaving}
				>
					{$i18n.t('echo.common.cancel')}
				</button>
				<button
					type="button"
					class="inline-flex items-center px-4 py-2 text-sm font-medium rounded-xl text-white bg-blue-600 hover:bg-blue-700 active:bg-blue-800 transition shadow-sm disabled:opacity-50"
					on:click={handleSave}
					disabled={isSaving}
				>
					{#if isSaving}
						<EchoSpinner className="size-4 mr-2" />
						{$i18n.t('echo.meta.saving')}
					{:else}
						{$i18n.t('echo.common.save')}
					{/if}
				</button>
			</div>
		</div>
	</div>
{/if}

<EchoConfirmDialog
	bind:show={showDeleteConfirm}
	title={$i18n.t('echo.common.delete')}
	message={$i18n.t('echo.meta.delete_confirm', { id: deleteTarget?.memory_id ?? '' })}
	confirmLabel={$i18n.t('echo.common.delete')}
	cancelLabel={$i18n.t('echo.common.cancel')}
	on:confirm={confirmDelete}
	on:cancel={() => (deleteTarget = null)}
/>
