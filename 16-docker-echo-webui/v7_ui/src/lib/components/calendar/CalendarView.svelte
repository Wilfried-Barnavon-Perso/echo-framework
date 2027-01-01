<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.2 -->
<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import {
		SCHEDULED_TASKS_CALENDAR_ID,
		deleteCalendar,
		getCalendarEvents,
		getCalendars,
		type CalendarEventModel,
		type CalendarModel
	} from '$lib/apis/calendar';
	import { dateFromNs, nsFromDate } from '$lib/utils/schedule';
	import ConfirmDialog from '$lib/components/chat/ConfirmDialog.svelte';
	import Icon from '$lib/components/icons/Icon.svelte';
	import CalendarSidebar from './CalendarSidebar.svelte';
	import CalendarEventChip from './CalendarEventChip.svelte';
	import CalendarEventModal from './CalendarEventModal.svelte';
	import CreateCalendarModal from './CreateCalendarModal.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');
	type ViewMode = 'month' | 'week' | 'day';

	let calendars = $state<CalendarModel[]>([]);
	let hiddenIds = $state<string[]>([]);
	let events = $state<CalendarEventModel[]>([]);
	let viewMode = $state<ViewMode>('month');
	let cursor = $state(new Date());
	let loading = $state(true);

	let showEventModal = $state(false);
	let editingEvent = $state<CalendarEventModel | null>(null);
	let newEventDate = $state<Date | null>(null);
	let showCalendarModal = $state(false);
	let editingCalendar = $state<CalendarModel | null>(null);
	let deleteCalTarget = $state<CalendarModel | null>(null);
	let showDeleteCalConfirm = $state(false);

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	const sameDay = (a: Date, b: Date) =>
		a.getFullYear() === b.getFullYear() &&
		a.getMonth() === b.getMonth() &&
		a.getDate() === b.getDate();

	const startOfWeekMonday = (date: Date) => {
		const d = new Date(date.getFullYear(), date.getMonth(), date.getDate());
		const offset = (d.getDay() + 6) % 7;
		d.setDate(d.getDate() - offset);
		return d;
	};

	const visibleDays = $derived.by(() => {
		if (viewMode === 'day') {
			return [new Date(cursor.getFullYear(), cursor.getMonth(), cursor.getDate())];
		}
		if (viewMode === 'week') {
			const start = startOfWeekMonday(cursor);
			return Array.from({ length: 7 }, (_, i) => {
				const d = new Date(start);
				d.setDate(start.getDate() + i);
				return d;
			});
		}
		const firstOfMonth = new Date(cursor.getFullYear(), cursor.getMonth(), 1);
		const gridStart = startOfWeekMonday(firstOfMonth);
		return Array.from({ length: 42 }, (_, i) => {
			const d = new Date(gridStart);
			d.setDate(gridStart.getDate() + i);
			return d;
		});
	});

	const colorByCalendar = $derived(
		Object.fromEntries(calendars.map((c) => [c.id, c.color || (c.id === SCHEDULED_TASKS_CALENDAR_ID ? '#8b5cf6' : '#3b82f6')]))
	);

	const loadEvents = async () => {
		const days = visibleDays;
		if (days.length === 0) return;
		const start = new Date(days[0]);
		start.setHours(0, 0, 0, 0);
		const end = new Date(days[days.length - 1]);
		end.setDate(end.getDate() + 1);
		end.setHours(0, 0, 0, 0);
		loading = true;
		try {
			events = await getCalendarEvents(getToken(), String(nsFromDate(start)), String(nsFromDate(end)));
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		} finally {
			loading = false;
		}
	};

	const loadCalendarsAndEvents = async () => {
		try {
			calendars = await getCalendars(getToken());
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
		await loadEvents();
	};

	const eventsForDay = (day: Date) =>
		events.filter(
			(ev) => !hiddenIds.includes(ev.calendar_id) && sameDay(dateFromNs(ev.start_at), day)
		);

	const shiftCursor = (dir: number) => {
		const next = new Date(cursor);
		if (viewMode === 'month') next.setMonth(next.getMonth() + dir);
		else if (viewMode === 'week') next.setDate(next.getDate() + dir * 7);
		else next.setDate(next.getDate() + dir);
		cursor = next;
		void loadEvents();
	};

	const handleEventClick = (ev: CalendarEventModel) => {
		if (ev.calendar_id === SCHEDULED_TASKS_CALENDAR_ID) {
			const chatId = ev.meta?.chat_id;
			const autoId = ev.meta?.automation_id;
			const runId = ev.meta?.run_id;
			if (typeof chatId === 'string' && chatId) {
				void goto(`/c/${encodeURIComponent(chatId)}`);
			} else if (typeof autoId === 'string' && autoId) {
				const qs = typeof runId === 'string' && runId ? `?run=${encodeURIComponent(runId)}` : '';
				void goto(`/automations/${encodeURIComponent(autoId)}${qs}`);
			}
			return;
		}
		editingEvent = ev;
		newEventDate = null;
		showEventModal = true;
	};

	const openCreateEvent = (day: Date) => {
		editingEvent = null;
		newEventDate = day;
		showEventModal = true;
	};

	const confirmDeleteCalendar = async () => {
		if (!deleteCalTarget) return;
		try {
			await deleteCalendar(getToken(), deleteCalTarget.id);
			deleteCalTarget = null;
			await loadCalendarsAndEvents();
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};

	const headerTitle = $derived(
		cursor.toLocaleDateString(undefined, {
			month: 'long',
			year: 'numeric',
			...(viewMode === 'day' ? { day: 'numeric' } : {})
		})
	);

	const today = new Date();

	onMount(() => {
		void loadCalendarsAndEvents();
	});
</script>

<div class="mx-auto flex h-full w-full max-w-7xl flex-col gap-4 p-4">
	<header class="flex flex-wrap items-center justify-between gap-2">
		<div class="flex items-center gap-2">
			<h1 class="text-base font-semibold capitalize text-gray-900 dark:text-gray-100">
				{headerTitle}
			</h1>
			<div class="flex items-center rounded-lg border border-gray-200 dark:border-gray-700">
				<button type="button" onclick={() => shiftCursor(-1)} class="px-2 py-1 text-xs hover:bg-gray-100 dark:hover:bg-gray-800">‹</button>
				<button
					type="button"
					onclick={() => {
						cursor = new Date();
						void loadEvents();
					}}
					class="border-x border-gray-200 px-2.5 py-1 text-xs hover:bg-gray-100 dark:border-gray-700 dark:hover:bg-gray-800"
				>
					{$i18n.t('echo.calendar.today', { defaultValue: 'Today' })}
				</button>
				<button type="button" onclick={() => shiftCursor(1)} class="px-2 py-1 text-xs hover:bg-gray-100 dark:hover:bg-gray-800">›</button>
			</div>
		</div>

		<div class="flex items-center gap-2">
			<div class="flex rounded-lg border border-gray-200 p-0.5 text-xs dark:border-gray-700">
				{#each ['month', 'week', 'day'] as mode (mode)}
					<button
						type="button"
						onclick={() => {
							viewMode = mode as ViewMode;
							void loadEvents();
						}}
						class="rounded-md px-2.5 py-1 capitalize {viewMode === mode
							? 'bg-gray-900 text-white dark:bg-gray-100 dark:text-gray-900'
							: 'text-gray-600 dark:text-gray-300'}"
					>
						{$i18n.t(`echo.calendar.view_${mode}`, { defaultValue: mode })}
					</button>
				{/each}
			</div>
			<button
				type="button"
				onclick={() => openCreateEvent(cursor)}
				class="inline-flex items-center gap-1 rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-black dark:bg-gray-100 dark:text-gray-900"
			>
				<Icon name="plus" className="size-3.5" />
				<span>{$i18n.t('echo.calendar.new_event', { defaultValue: 'New event' })}</span>
			</button>
		</div>
	</header>

	<div class="flex min-h-0 flex-1 flex-col gap-4 lg:flex-row">
		<CalendarSidebar
			{calendars}
			bind:hiddenIds
			onCreateCalendar={() => {
				editingCalendar = null;
				showCalendarModal = true;
			}}
			onEditCalendar={(cal) => {
				editingCalendar = cal;
				showCalendarModal = true;
			}}
			onDeleteCalendar={(cal) => {
				deleteCalTarget = cal;
				showDeleteCalConfirm = true;
			}}
		/>

		<div class="min-w-0 flex-1 overflow-auto rounded-2xl border border-gray-200 bg-white dark:border-gray-800 dark:bg-gray-900">
			{#if loading}
				<p class="py-12 text-center text-xs text-gray-500">{$i18n.t('echo.common.loading')}</p>
			{:else}
				<div class="grid {viewMode === 'day' ? 'grid-cols-1' : 'grid-cols-7'} divide-x divide-y divide-gray-100 dark:divide-gray-800">
					{#each visibleDays as day (day.toISOString())}
						{@const isCurrentMonth = day.getMonth() === cursor.getMonth()}
						{@const isToday = sameDay(day, today)}
						{@const dayEvents = eventsForDay(day)}
						<div
							role="button"
							tabindex="0"
							onclick={() => openCreateEvent(day)}
							onkeydown={(e) => {
								if (e.key === 'Enter' || e.key === ' ') {
									e.preventDefault();
									openCreateEvent(day);
								}
							}}
							class="flex {viewMode === 'month' ? 'min-h-24' : 'min-h-64'} flex-col gap-1 p-1.5 text-left transition hover:bg-gray-50/70 dark:hover:bg-gray-800/30 {viewMode === 'month' && !isCurrentMonth ? 'opacity-45' : ''}"
						>
							<span class="inline-flex size-6 items-center justify-center self-end rounded-full text-[11px] font-medium tabular-nums {isToday ? 'bg-gray-900 text-white dark:bg-gray-100 dark:text-gray-900' : 'text-gray-600 dark:text-gray-300'}">
								{day.getDate()}
							</span>
							{#each dayEvents as ev (`${ev.id}-${ev.start_at}`)}
								<CalendarEventChip
									event={ev}
									color={colorByCalendar[ev.calendar_id] ?? '#3b82f6'}
									onclick={handleEventClick}
								/>
							{/each}
						</div>
					{/each}
				</div>
			{/if}
		</div>
	</div>
</div>

<CalendarEventModal
	bind:show={showEventModal}
	event={editingEvent}
	{calendars}
	defaultDate={newEventDate}
	onsave={() => void loadEvents()}
/>

<CreateCalendarModal
	bind:show={showCalendarModal}
	calendar={editingCalendar}
	onsave={() => void loadCalendarsAndEvents()}
/>

<ConfirmDialog
	bind:show={showDeleteCalConfirm}
	title={$i18n.t('echo.calendar.delete_calendar', { defaultValue: 'Delete calendar' })}
	message={deleteCalTarget?.name ?? ''}
	confirmLabel={$i18n.t('echo.common.delete')}
	onConfirm={confirmDeleteCalendar}
/>
