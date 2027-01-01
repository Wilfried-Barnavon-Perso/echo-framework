<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import type { AdminUsersPage } from '$lib/apis/admin';
	import Badge from '$lib/components/common/Badge.svelte';
	import Pagination from '$lib/components/common/Pagination.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');
	const ONLINE_THRESHOLD_SEC = 180;

	let {
		users = [],
		total = 0,
		page = $bindable(1),
		orderBy = 'name',
		direction = 'asc',
		onSort,
		onPageChange,
		onOpenChats,
		onOpenPreview
	}: {
		users?: AdminUsersPage['users'];
		total?: number;
		page?: number;
		orderBy?: string;
		direction?: string;
		onSort?: (column: string) => void;
		onPageChange?: (nextPage: number) => void;
		onOpenChats?: (u: AdminUsersPage['users'][number]) => void;
		onOpenPreview?: (u: AdminUsersPage['users'][number]) => void;
	} = $props();

	const nowSec = $derived(Math.floor(Date.now() / 1000));
	const isOnline = (lastActiveAt?: number) =>
		typeof lastActiveAt === 'number' && nowSec - lastActiveAt < ONLINE_THRESHOLD_SEC;

	const columns = [
		{ id: 'name', labelKey: 'echo.admin.col_name', fallback: 'Nom' },
		{ id: 'email', labelKey: 'echo.admin.col_email', fallback: 'E-mail' },
		{ id: 'role', labelKey: 'echo.admin.col_role', fallback: 'Rôle' },
		{ id: 'last_active_at', labelKey: 'echo.admin.col_activity', fallback: 'Présence' }
	] as const;
</script>

<div class="space-y-3">
	<div class="overflow-x-auto rounded-xl border border-gray-200/80 dark:border-gray-800">
		<table class="min-w-full border-collapse text-left text-xs">
			<thead class="bg-gray-50 text-[11px] uppercase tracking-wide text-gray-500 dark:bg-gray-800/60 dark:text-gray-400">
				<tr>
					{#each columns as col (col.id)}
						<th class="px-3 py-2 font-semibold">
							<button
								type="button"
								onclick={() => onSort?.(col.id)}
								class="inline-flex items-center gap-1 hover:text-gray-900 dark:hover:text-gray-100"
							>
								<span>{$i18n.t(col.labelKey, { defaultValue: col.fallback })}</span>
								{#if orderBy === col.id}
									<span>{direction === 'desc' ? '↓' : '↑'}</span>
								{/if}
							</button>
						</th>
					{/each}
					<th class="px-3 py-2 text-right font-semibold">
						{$i18n.t('echo.admin.col_actions', { defaultValue: 'Actions' })}
					</th>
				</tr>
			</thead>
			<tbody class="divide-y divide-gray-200/70 dark:divide-gray-800">
				{#each users as item (item.id)}
					<tr class="hover:bg-gray-50/60 dark:hover:bg-gray-800/30">
						<td class="px-3 py-2 font-medium">{item.name || item.id}</td>
						<td class="px-3 py-2 text-gray-500 dark:text-gray-400">{item.email || '—'}</td>
						<td class="px-3 py-2">
							<Badge tone={item.role === 'admin' ? 'info' : 'neutral'}>{item.role}</Badge>
						</td>
						<td class="px-3 py-2">
							<span class="inline-flex items-center gap-1.5">
								<span
									class="size-2 rounded-full {isOnline(item.last_active_at)
										? 'bg-emerald-500'
										: 'bg-gray-300 dark:bg-gray-600'}"
								></span>
								<span class="text-[11px] text-gray-500 dark:text-gray-400">
									{#if isOnline(item.last_active_at)}
										{$i18n.t('echo.admin.presence_online', { defaultValue: 'En ligne' })}
									{:else if item.last_active_at}
										{new Date(item.last_active_at * 1000).toLocaleDateString()}
									{:else}
										—
									{/if}
								</span>
							</span>
						</td>
						<td class="px-3 py-2 text-right">
							<div class="inline-flex items-center gap-1.5">
								<button
									type="button"
									onclick={() => onOpenChats?.(item)}
									class="rounded-md border border-gray-200 px-2 py-1 text-[11px] hover:bg-gray-100 dark:border-gray-700 dark:hover:bg-gray-800"
								>
									{$i18n.t('echo.admin.btn_chats', { defaultValue: 'Chats' })}
								</button>
								<button
									type="button"
									onclick={() => onOpenPreview?.(item)}
									class="rounded-md border border-gray-200 px-2 py-1 text-[11px] hover:bg-gray-100 dark:border-gray-700 dark:hover:bg-gray-800"
								>
									{$i18n.t('echo.admin.btn_preview', { defaultValue: 'Accès' })}
								</button>
							</div>
						</td>
					</tr>
				{/each}
			</tbody>
		</table>
	</div>

	<Pagination bind:page count={total} perPage={30} onchange={(next) => onPageChange?.(next)} />
</div>
