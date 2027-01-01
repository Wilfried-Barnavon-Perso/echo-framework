<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { toast } from 'svelte-sonner';
	import {
		SCHEDULED_TASKS_CALENDAR_ID,
		createCalendarEvent,
		deleteCalendarEvent,
		rsvpCalendarEvent,
		updateCalendarEvent,
		type CalendarEventModel,
		type CalendarModel,
		type RsvpStatus
	} from '$lib/apis/calendar';
	import { user } from '$lib/stores';
	import { dateFromNs, nsFromDate } from '$lib/utils/schedule';
	import Icon from '$lib/components/icons/Icon.svelte';
	import MemberSelector, { type SelectedMember } from '$lib/components/workspace/common/MemberSelector.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');
	const pad2 = (n: number) => String(n).padStart(2, '0');
	const toInputDateTime = (d: Date) =>
		`${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}T${pad2(d.getHours())}:${pad2(d.getMinutes())}`;

	let {
		show = $bindable(false),
		event = null,
		calendars = [],
		defaultDate = null,
		onsave
	}: {
		show?: boolean;
		event?: CalendarEventModel | null;
		calendars?: CalendarModel[];
		defaultDate?: Date | null;
		onsave?: () => void;
	} = $props();

	let calendarId = $state('');
	let title = $state('');
	let description = $state('');
	let location = $state('');
	let allDay = $state(false);
	let startStr = $state('');
	let endStr = $state('');
	let rrule = $state('');
	let alertMinutes = $state('10');
	let attendees = $state<SelectedMember[]>([]);
	let saving = $state(false);
	let errorMsg = $state('');

	const writableCalendars = $derived(
		calendars.filter((c) => !c.is_system && c.id !== SCHEDULED_TASKS_CALENDAR_ID)
	);
	const myAttendee = $derived(
		event?.attendees?.find((a) => a.user_id === $user?.id) ?? null
	);

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	$effect(() => {
		if (!show) return;
		errorMsg = '';
		if (event) {
			calendarId = event.calendar_id;
			title = event.title ?? '';
			description = event.description ?? '';
			location = event.location ?? '';
			allDay = Boolean(event.all_day);
			startStr = toInputDateTime(dateFromNs(event.start_at));
			endStr = event.end_at ? toInputDateTime(dateFromNs(event.end_at)) : '';
			rrule = event.rrule ?? '';
			alertMinutes =
				typeof event.meta?.alert_minutes === 'number' ? String(event.meta.alert_minutes) : '10';
			attendees = (event.attendees ?? []).map((a) => ({ id: a.user_id }));
		} else {
			const start = defaultDate ? new Date(defaultDate) : new Date();
			start.setMinutes(0, 0, 0);
			const end = new Date(start.getTime() + 60 * 60 * 1000);
			calendarId = writableCalendars.find((c) => c.is_default)?.id ?? writableCalendars[0]?.id ?? '';
			title = '';
			description = '';
			location = '';
			allDay = false;
			startStr = toInputDateTime(start);
			endStr = toInputDateTime(end);
			rrule = '';
			alertMinutes = '10';
			attendees = [];
		}
	});

	const submit = async () => {
		errorMsg = '';
		if (!title.trim() || !calendarId || !startStr) {
			errorMsg = $i18n.t('echo.calendar.event_fields_required', {
				defaultValue: 'Title, calendar and start date are required.'
			});
			return;
		}
		const alertVal = Number.parseInt(alertMinutes, 10);
		const payload = {
			calendar_id: calendarId,
			title: title.trim(),
			description: description.trim() || null,
			location: location.trim() || null,
			all_day: allDay,
			start_at: nsFromDate(startStr),
			end_at: endStr ? nsFromDate(endStr) : null,
			rrule: rrule.trim() || null,
			meta: {
				...(event?.meta ?? {}),
				alert_minutes: Number.isFinite(alertVal) ? alertVal : -1
			},
			attendees: attendees.map((a) => ({ user_id: a.id }))
		};
		saving = true;
		try {
			const token = getToken();
			if (event) {
				await updateCalendarEvent(token, event.id, payload);
			} else {
				await createCalendarEvent(token, payload);
			}
			toast.success($i18n.t('echo.calendar.event_saved', { defaultValue: 'Event saved.' }));
			show = false;
			onsave?.();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : $i18n.t('echo.common.error');
		} finally {
			saving = false;
		}
	};

	const remove = async () => {
		if (!event) return;
		saving = true;
		try {
			await deleteCalendarEvent(getToken(), event.id);
			show = false;
			onsave?.();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : $i18n.t('echo.common.error');
		} finally {
			saving = false;
		}
	};

	const sendRsvp = async (status: RsvpStatus) => {
		if (!event) return;
		try {
			await rsvpCalendarEvent(getToken(), event.id, status);
			toast.success($i18n.t('echo.calendar.rsvp_updated', { defaultValue: 'RSVP updated.' }));
			onsave?.();
		} catch (err) {
			toast.error(err instanceof Error ? err.message : $i18n.t('echo.common.error'));
		}
	};
</script>

{#if show}
	<div class="fixed inset-0 z-[160] flex items-center justify-center overflow-y-auto bg-black/50 p-4">
		<div
			role="dialog"
			aria-modal="true"
			aria-label={event
				? $i18n.t('echo.calendar.edit_event', { defaultValue: 'Edit event' })
				: $i18n.t('echo.calendar.new_event', { defaultValue: 'New event' })}
			class="my-auto w-full max-w-lg rounded-2xl border border-gray-200 bg-white p-5 shadow-2xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="mb-3 flex items-center justify-between">
				<h2 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
					{event
						? $i18n.t('echo.calendar.edit_event', { defaultValue: 'Edit event' })
						: $i18n.t('echo.calendar.new_event', { defaultValue: 'New event' })}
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

			{#if myAttendee}
				<div class="mb-3 flex flex-wrap items-center gap-1.5 rounded-lg bg-gray-50 px-3 py-2 text-xs dark:bg-gray-800">
					<span class="mr-1 font-medium">RSVP:</span>
					{#each ['accepted', 'tentative', 'declined'] as status (status)}
						<button
							type="button"
							onclick={() => void sendRsvp(status as RsvpStatus)}
							class="rounded-md border px-2 py-0.5 {myAttendee.status === status
								? 'border-gray-900 bg-gray-900 text-white dark:border-gray-100 dark:bg-gray-100 dark:text-gray-900'
								: 'border-gray-300 dark:border-gray-600'}"
						>
							{status}
						</button>
					{/each}
				</div>
			{/if}

			<form
				class="flex flex-col gap-3 text-xs"
				onsubmit={(e) => {
					e.preventDefault();
					void submit();
				}}
			>
				<label for="event-title" class="flex flex-col gap-1">
					<span class="font-medium">{$i18n.t('echo.calendar.event_title', { defaultValue: 'Title' })}</span>
					<input id="event-title" name="event_title" type="text" bind:value={title} required class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-sm outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950" />
				</label>

				<div class="grid gap-3 sm:grid-cols-2">
					<label for="event-calendar" class="flex flex-col gap-1">
						<span class="font-medium">{$i18n.t('echo.calendar.calendar_label', { defaultValue: 'Calendar' })}</span>
						<select id="event-calendar" name="event_calendar_id" bind:value={calendarId} class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 dark:border-gray-700 dark:bg-gray-950">
							{#each writableCalendars as cal (cal.id)}
								<option value={cal.id}>{cal.name}</option>
							{/each}
						</select>
					</label>

					<label for="event-alert" class="flex flex-col gap-1">
						<span class="font-medium">{$i18n.t('echo.calendar.alert_label', { defaultValue: 'Alert' })}</span>
						<select id="event-alert" name="event_alert_minutes" bind:value={alertMinutes} class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 dark:border-gray-700 dark:bg-gray-950">
							<option value="-1">{$i18n.t('echo.calendar.alert_none', { defaultValue: 'None' })}</option>
							<option value="0">{$i18n.t('echo.calendar.alert_at_start', { defaultValue: 'At time of event' })}</option>
							<option value="5">5 min</option>
							<option value="10">10 min</option>
							<option value="30">30 min</option>
							<option value="60">1 h</option>
						</select>
					</label>
				</div>

				<label for="event-all-day" class="inline-flex cursor-pointer items-center gap-2">
					<input id="event-all-day" name="event_all_day" type="checkbox" bind:checked={allDay} class="size-4 rounded border-gray-300 accent-gray-900" />
					<span>{$i18n.t('echo.calendar.all_day', { defaultValue: 'All day' })}</span>
				</label>

				<div class="grid gap-3 sm:grid-cols-2">
					<label for="event-start" class="flex flex-col gap-1">
						<span class="font-medium">{$i18n.t('echo.calendar.start_label', { defaultValue: 'Start' })}</span>
						<input id="event-start" name="event_start" type="datetime-local" bind:value={startStr} required class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 dark:border-gray-700 dark:bg-gray-950" />
					</label>
					<label for="event-end" class="flex flex-col gap-1">
						<span class="font-medium">{$i18n.t('echo.calendar.end_label', { defaultValue: 'End' })}</span>
						<input id="event-end" name="event_end" type="datetime-local" bind:value={endStr} class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 dark:border-gray-700 dark:bg-gray-950" />
					</label>
				</div>

				<label for="event-location" class="flex flex-col gap-1">
					<span class="font-medium">{$i18n.t('echo.calendar.location_label', { defaultValue: 'Location' })}</span>
					<input id="event-location" name="event_location" type="text" bind:value={location} class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 dark:border-gray-700 dark:bg-gray-950" />
				</label>

				<label for="event-rrule" class="flex flex-col gap-1">
					<span class="font-medium">{$i18n.t('echo.calendar.rrule_label', { defaultValue: 'Recurrence (RRULE, optional)' })}</span>
					<input id="event-rrule" name="event_rrule" type="text" bind:value={rrule} placeholder="RRULE:FREQ=WEEKLY;BYDAY=MO" class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 font-mono dark:border-gray-700 dark:bg-gray-950" />
				</label>

				<label for="event-description" class="flex flex-col gap-1">
					<span class="font-medium">{$i18n.t('echo.calendar.description_label', { defaultValue: 'Description' })}</span>
					<textarea id="event-description" name="event_description" rows={3} bind:value={description} class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 dark:border-gray-700 dark:bg-gray-950"></textarea>
				</label>

				<div class="flex flex-col gap-1">
					<span class="font-medium">{$i18n.t('echo.calendar.attendees_label', { defaultValue: 'Attendees' })}</span>
					<MemberSelector bind:selected={attendees} inputId="event-attendee-search" inputName="event_attendee_search" />
				</div>

				{#if errorMsg}
					<p class="text-xs text-red-600 dark:text-red-400">{errorMsg}</p>
				{/if}

				<div class="flex items-center justify-between gap-2 pt-2">
					<div>
						{#if event}
							<button type="button" disabled={saving} onclick={() => void remove()} class="rounded-lg border border-red-200 px-3 py-1.5 text-red-600 hover:bg-red-50 dark:border-red-900/60 dark:text-red-400">
								{$i18n.t('echo.common.delete')}
							</button>
						{/if}
					</div>
					<div class="flex gap-2">
						<button type="button" onclick={() => (show = false)} class="rounded-lg border border-gray-200 px-3 py-1.5 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800">
							{$i18n.t('echo.common.cancel')}
						</button>
						<button type="submit" disabled={saving} class="rounded-lg bg-gray-900 px-4 py-1.5 font-medium text-white hover:bg-black disabled:opacity-50 dark:bg-gray-100 dark:text-gray-900">
							{$i18n.t('echo.common.save')}
						</button>
					</div>
				</div>
			</form>
		</div>
	</div>
{/if}
