<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, onDestroy } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { searchUsers } from '$lib/apis/users';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	export interface SelectedMember {
		id: string;
		name?: string;
		email?: string;
		role?: string;
	}

	let {
		selected = $bindable<SelectedMember[]>([]),
		excludeIds = [],
		inputId = 'member-selector-input',
		inputName = 'member_selector_query',
		placeholder = '',
		single = false,
		onSelect
	}: {
		selected?: SelectedMember[];
		excludeIds?: string[];
		inputId?: string;
		inputName?: string;
		placeholder?: string;
		single?: boolean;
		onSelect?: (member: SelectedMember) => void;
	} = $props();

	let query = $state('');
	let results = $state<SelectedMember[]>([]);
	let loading = $state(false);
	let timer: ReturnType<typeof setTimeout> | null = null;

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	const runSearch = async (term: string) => {
		const cleaned = term.trim();
		if (!cleaned) {
			results = [];
			return;
		}
		loading = true;
		try {
			const users = await searchUsers(getToken(), cleaned);
			const blocked = new Set([...excludeIds, ...selected.map((m) => m.id)]);
			results = users.filter((u) => !blocked.has(u.id));
		} catch {
			results = [];
		} finally {
			loading = false;
		}
	};

	const scheduleSearch = () => {
		if (timer) clearTimeout(timer);
		timer = setTimeout(() => void runSearch(query), 250);
	};

	const pick = (member: SelectedMember) => {
		if (single) {
			selected = [member];
		} else if (!selected.some((m) => m.id === member.id)) {
			selected = [...selected, member];
		}
		onSelect?.(member);
		query = '';
		results = [];
	};

	const remove = (id: string) => {
		selected = selected.filter((m) => m.id !== id);
	};

	onDestroy(() => {
		if (timer) clearTimeout(timer);
	});
</script>

<div class="flex flex-col gap-2">
	{#if selected.length > 0}
		<div class="flex flex-wrap gap-1.5">
			{#each selected as member (member.id)}
				<span class="inline-flex items-center gap-1 rounded-full border border-gray-200 bg-gray-50 px-2.5 py-0.5 text-xs text-gray-800 dark:border-gray-700 dark:bg-gray-800 dark:text-gray-200">
					<span>{member.name || member.email || member.id}</span>
					<button
						type="button"
						aria-label={$i18n.t('echo.common.delete')}
						onclick={() => remove(member.id)}
						class="rounded-full p-0.5 text-gray-400 hover:text-gray-700 dark:hover:text-gray-200"
					>
						<Icon name="x" className="size-3" />
					</button>
				</span>
			{/each}
		</div>
	{/if}

	<div class="relative">
		<input
			id={inputId}
			name={inputName}
			type="search"
			bind:value={query}
			oninput={scheduleSearch}
			placeholder={placeholder || $i18n.t('echo.access.search_users', { defaultValue: 'Search users...' })}
			class="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs text-gray-900 outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950 dark:text-gray-100"
		/>
		{#if loading}
			<span class="absolute right-2.5 top-1/2 -translate-y-1/2 text-[11px] text-gray-400">
				{$i18n.t('echo.common.loading')}
			</span>
		{/if}
	</div>

	{#if results.length > 0}
		<ul class="max-h-40 overflow-y-auto rounded-lg border border-gray-200 bg-white shadow-sm dark:border-gray-700 dark:bg-gray-900">
			{#each results as user (user.id)}
				<li>
					<button
						type="button"
						onclick={() => pick(user)}
						class="flex w-full items-center justify-between px-3 py-1.5 text-left text-xs hover:bg-gray-100 dark:hover:bg-gray-800"
					>
						<span class="font-medium text-gray-900 dark:text-gray-100">{user.name || user.id}</span>
						{#if user.email}
							<span class="truncate pl-2 text-gray-500">{user.email}</span>
						{/if}
					</button>
				</li>
			{/each}
		</ul>
	{/if}
</div>
