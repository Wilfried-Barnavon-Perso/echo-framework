<script>
	import { getContext } from 'svelte';
	const i18n = getContext('i18n');

	import StatusItem from './StatusHistory/StatusItem.svelte';
	import equal from 'fast-deep-equal';
	export let statusHistory = [];
	export let expand = false;
	export let messageDone = false;

	let showHistory = true;

	$: if (expand) {
		showHistory = true;
	} else {
		showHistory = false;
	}

	let history = [];

	$: if (!equal(statusHistory, history)) {
		history = Array.isArray(statusHistory) ? [...statusHistory] : [];
	}

	$: visibleEntries = history.filter(
		(s) => s && s.kind !== 'running_clear' && s.hidden !== true
	);
	$: runningEntry = !messageDone
		? (visibleEntries.filter((s) => s.kind === 'running').at(-1) ?? null)
		: null;
	$: majorEntries = visibleEntries.filter((s) => s.kind !== 'running' && s.kind !== 'error');
	$: errorEntries = visibleEntries.filter((s) => s.kind === 'error');
	$: durableCount = majorEntries.length + errorEntries.length;
	$: timelineEntries = [...majorEntries, ...errorEntries, ...(runningEntry ? [runningEntry] : [])];
	$: headerStatus = majorEntries.at(-1) ?? errorEntries.at(-1) ?? null;
	$: canExpand = timelineEntries.length > 1;
</script>

{#if timelineEntries.length > 0}
	<div class="text-[0.90625rem] flex flex-col w-full">
		<div class="relative w-full">
			{#if canExpand}
				<button
					class="absolute inset-0"
					aria-label={$i18n.t('Toggle status history')}
					aria-expanded={showHistory}
					on:click={() => {
						showHistory = !showHistory;
					}}
				></button>
			{/if}
			<div class="relative pointer-events-none flex items-center gap-2">
				{#if runningEntry}
					<div class="flex-1 min-w-0">
						<StatusItem status={runningEntry} done={false} clamp={!showHistory} />
					</div>
					{#if errorEntries.length > 0}
						<span
							class="shrink-0 inline-flex items-center rounded px-1.5 py-0.5 text-xs font-medium bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300"
						>
							⚠️ {errorEntries.length}
						</span>
					{/if}
				{:else if showHistory && durableCount > 1}
					<div class="flex-1 min-w-0 text-gray-500 dark:text-gray-400 text-[0.90625rem] py-0.5">
						{$i18n.t('echo.status.activity_header', { count: durableCount })}
					</div>
					{#if errorEntries.length > 0}
						<span
							class="shrink-0 inline-flex items-center rounded px-1.5 py-0.5 text-xs font-medium bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300"
						>
							⚠️ {errorEntries.length}
						</span>
					{/if}
				{:else if headerStatus}
					<div class="flex-1 min-w-0">
						<StatusItem
							status={headerStatus}
							done={true}
							clamp={!showHistory || durableCount > 1}
						/>
					</div>
					{#if errorEntries.length > 0 && headerStatus.kind !== 'error'}
						<span
							class="shrink-0 inline-flex items-center rounded px-1.5 py-0.5 text-xs font-medium bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300"
						>
							⚠️ {errorEntries.length}
						</span>
					{/if}
				{/if}
			</div>
		</div>

		{#if showHistory && timelineEntries.length > 1}
			<div class="flex flex-row">
				<div class="w-full">
					{#each timelineEntries as entry, idx}
						<div class="flex items-stretch gap-2 mb-1">
							<div class=" ">
								<div class="pt-3 px-1 mb-1.5">
									<span class="relative flex size-1.5 rounded-full justify-center items-center">
										<span
											class="relative inline-flex size-1.5 rounded-full {entry.kind === 'running'
												? 'bg-blue-500 dark:bg-blue-400 animate-pulse'
												: entry.kind === 'error'
													? 'bg-amber-500 dark:bg-amber-400'
													: 'bg-gray-500 dark:bg-gray-400'}"
										></span>
									</span>
								</div>
								{#if idx !== timelineEntries.length - 1}
									<div
										class="w-[0.03125rem] ml-[0.40625rem] h-[calc(100%-14px)] bg-gray-300 dark:bg-gray-700"
									></div>
								{/if}
							</div>

							{#if entry.kind === 'error'}
								<div class="flex-1 min-w-0 text-amber-600 dark:text-amber-400">
									<StatusItem status={entry} done={true} clamp={false} />
								</div>
							{:else}
								<StatusItem status={entry} done={entry.kind !== 'running'} clamp={false} />
							{/if}
						</div>
					{/each}
				</div>
			</div>
		{/if}
	</div>
{/if}
