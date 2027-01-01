<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import {
		SCHEDULED_TASKS_CALENDAR_ID,
		type CalendarEventModel
	} from '$lib/apis/calendar';
	import { dateFromNs } from '$lib/utils/schedule';

	let {
		event,
		color = '#3b82f6',
		onclick
	}: {
		event: CalendarEventModel;
		color?: string;
		onclick?: (ev: CalendarEventModel) => void;
	} = $props();

	const isScheduled = $derived(event.calendar_id === SCHEDULED_TASKS_CALENDAR_ID);
	const resolvedColor = $derived(event.color || (isScheduled ? '#8b5cf6' : color));
	const timeLabel = $derived.by(() => {
		if (event.all_day) return '';
		const d = dateFromNs(event.start_at);
		return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
	});
</script>

<button
	type="button"
	onclick={(e) => {
		e.stopPropagation();
		onclick?.(event);
	}}
	style="border-left-color: {resolvedColor}; background-color: {resolvedColor}1a;"
	class="flex w-full items-center gap-1 truncate rounded border-l-2 px-1.5 py-0.5 text-left text-[11px] leading-tight text-gray-900 transition hover:brightness-95 dark:text-gray-100 {event.is_cancelled ? 'line-through opacity-60' : ''}"
>
	{#if timeLabel}
		<span class="shrink-0 font-mono text-[10px] opacity-75">{timeLabel}</span>
	{/if}
	<span class="truncate font-medium">{event.title}</span>
	{#if isScheduled && event.meta?.status === 'error'}
		<span class="ml-auto shrink-0 text-[10px] text-red-600 dark:text-red-400">!</span>
	{/if}
</button>
