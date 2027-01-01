<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';

	export interface AskUserOption {
		label: string;
		description?: string;
		recommended?: boolean;
	}

	export interface AskUserQuestion {
		id: string;
		header: string;
		question: string;
		options: AskUserOption[];
		allow_other?: boolean;
		show_recommended?: boolean;
		multi_select?: boolean;
	}

	export type AskUserAnswer =
		| { type: 'option'; option_index: number; label: string; description: string }
		| { type: 'other'; text: string }
		| { type: 'multi'; option_indices: number[]; labels: string[]; other_text?: string };

	let {
		show = $bindable(false),
		questions = [],
		allowOther = true,
		timeoutMs = null,
		onConfirm = () => {},
		onCancel = () => {}
	}: {
		show?: boolean;
		questions?: AskUserQuestion[];
		allowOther?: boolean;
		timeoutMs?: number | null;
		onConfirm?: (payload: { status: 'answered'; answers: Record<string, AskUserAnswer> }) => void;
		onCancel?: () => void;
	} = $props();

	let answers = $state<Record<string, AskUserAnswer>>({});
	let questionIndex = $state(0);
	let remainingSeconds = $state<number | null>(null);

	let question = $derived(questions[questionIndex]);
	let complete = $derived(questions.length > 0 && questions.every((q) => isQuestionValid(q, answers)));

	$effect(() => {
		if (!show) {
			remainingSeconds = null;
			return;
		}
		answers = {};
		questionIndex = 0;
		if (typeof timeoutMs !== 'number' || timeoutMs <= 0) {
			remainingSeconds = null;
			return;
		}
		remainingSeconds = Math.ceil(timeoutMs / 1000);
		const tickTimer = setInterval(() => {
			remainingSeconds = remainingSeconds !== null && remainingSeconds > 0 ? remainingSeconds - 1 : 0;
		}, 1000);
		const endTimer = setTimeout(() => {
			show = false;
			onCancel();
		}, timeoutMs);
		return () => {
			clearInterval(tickTimer);
			clearTimeout(endTimer);
		};
	});

	function isQuestionValid(q: AskUserQuestion, selected: Record<string, AskUserAnswer>): boolean {
		const a = selected[q.id];
		if (a?.type === 'multi') return a.labels.length > 0 || (a.other_text ?? '').trim() !== '';
		return a?.type === 'option' || (a?.type === 'other' && a.text.trim() !== '');
	}

	function allowsOther(q: AskUserQuestion): boolean {
		return q.allow_other ?? allowOther;
	}

	function isRecommended(q: AskUserQuestion, opt: AskUserOption, idx: number): boolean {
		return opt.recommended ?? (q.show_recommended !== false && idx === 0);
	}

	function submit(selected = answers) {
		if (!questions.every((q) => isQuestionValid(q, selected))) return;
		const normalized: Record<string, AskUserAnswer> = {};
		for (const q of questions) {
			const a = selected[q.id];
			if (a?.type === 'option') normalized[q.id] = a;
			else if (a?.type === 'other') normalized[q.id] = { type: 'other', text: a.text.trim() };
			else if (a?.type === 'multi') {
				const other = (a.other_text ?? '').trim();
				normalized[q.id] = {
					type: 'multi',
					option_indices: a.option_indices,
					labels: a.labels,
					...(other ? { other_text: other } : {})
				};
			}
		}
		show = false;
		onConfirm({ status: 'answered', answers: normalized });
	}

	function advance(selected = answers) {
		if (questionIndex < questions.length - 1) questionIndex += 1;
		else if (questions.every((q) => isQuestionValid(q, selected))) submit(selected);
	}

	function selectOption(q: AskUserQuestion, opt: AskUserOption, idx: number) {
		const next: Record<string, AskUserAnswer> = {
			...answers,
			[q.id]: { type: 'option', option_index: idx, label: opt.label, description: opt.description ?? '' }
		};
		answers = next;
		advance(next);
	}

	function toggleMultiOption(q: AskUserQuestion, opt: AskUserOption, idx: number) {
		const cur = answers[q.id];
		const indices = cur?.type === 'multi' ? cur.option_indices : [];
		const labels = cur?.type === 'multi' ? cur.labels : [];
		const other = cur?.type === 'multi' ? (cur.other_text ?? '') : '';
		const pos = indices.indexOf(idx);
		answers = {
			...answers,
			[q.id]: {
				type: 'multi',
				option_indices: pos >= 0 ? indices.filter((_, i) => i !== pos) : [...indices, idx],
				labels: pos >= 0 ? labels.filter((_, i) => i !== pos) : [...labels, opt.label],
				other_text: other
			}
		};
	}

	function updateOther(q: AskUserQuestion, text: string) {
		if (q.multi_select) {
			const cur = answers[q.id];
			answers = {
				...answers,
				[q.id]: {
					type: 'multi',
					option_indices: cur?.type === 'multi' ? cur.option_indices : [],
					labels: cur?.type === 'multi' ? cur.labels : [],
					other_text: text
				}
			};
		} else {
			answers = { ...answers, [q.id]: { type: 'other', text } };
		}
	}

	function otherValue(q: AskUserQuestion): string {
		const a = answers[q.id];
		return a?.type === 'multi' ? (a.other_text ?? '') : a?.type === 'other' ? a.text : '';
	}
</script>

{#if show && question}
	<section class="my-1 rounded-2xl border border-gray-200/70 bg-gray-50/70 px-3.5 py-3 dark:border-gray-800 dark:bg-white/[0.035]">
		<div class="space-y-2">
			<div class="flex items-center justify-between gap-3">
				<div class="flex items-baseline gap-1.5 text-sm font-medium text-gray-900 dark:text-gray-100">
					<span>{question.header}</span>
					{#if question.multi_select}
						<span class="text-[0.6875rem] font-normal text-gray-500">
							{$i18n.t('echo.ask_user.multi_hint', { defaultValue: '(Multi-select)' })}
						</span>
					{/if}
				</div>
				<div class="flex shrink-0 items-center gap-2 text-[0.6875rem] text-gray-500">
					{#if remainingSeconds !== null}
						<span class="tabular-nums">{remainingSeconds}s</span>
					{/if}
					{#if questions.length > 1}
						<span>{questionIndex + 1}/{questions.length}</span>
					{/if}
				</div>
			</div>
			<div class="text-xs text-gray-600 dark:text-gray-300">{question.question}</div>

			<div class="space-y-1">
				{#each question.options ?? [] as opt, idx (idx)}
					{@const multi = Boolean(question.multi_select)}
					{@const cur = answers[question.id]}
					{@const checked = multi
						? cur?.type === 'multi' && cur.option_indices.includes(idx)
						: cur?.type === 'option' && cur.option_index === idx}
					<button
						type="button"
						role={multi ? 'checkbox' : undefined}
						aria-checked={multi ? checked : undefined}
						class="flex w-full items-baseline gap-2 rounded-lg px-2 py-1.5 text-left text-xs transition {checked
							? 'bg-gray-200/80 text-gray-950 dark:bg-white/10 dark:text-white'
							: 'text-gray-700 hover:bg-gray-100 dark:text-gray-300 dark:hover:bg-white/5'}"
						onclick={() => (multi ? toggleMultiOption(question, opt, idx) : selectOption(question, opt, idx))}
					>
						{#if multi}
							<span
								aria-hidden="true"
								class="flex size-3.5 shrink-0 items-center justify-center rounded border text-[10px] {checked
									? 'border-gray-900 bg-gray-900 text-white dark:border-gray-100 dark:bg-gray-100 dark:text-gray-900'
									: 'border-gray-400'}"
							>
								{#if checked}✓{/if}
							</span>
						{/if}
						<span class="shrink-0 font-medium">{opt.label}</span>
						{#if opt.description}
							<span class="min-w-0 flex-1 truncate text-gray-500 dark:text-gray-400">{opt.description}</span>
						{/if}
						{#if isRecommended(question, opt, idx)}
							<span class="shrink-0 rounded-full bg-gray-200/80 px-1.5 py-0.5 text-[0.625rem] text-gray-600 dark:bg-white/10 dark:text-gray-300">
								{$i18n.t('echo.ask_user.recommended', { defaultValue: 'Recommended' })}
							</span>
						{/if}
					</button>
				{/each}

				{#if allowsOther(question)}
					<div class="flex items-center gap-2 rounded-lg px-2 py-1.5">
						<span class="shrink-0 text-xs text-gray-600 dark:text-gray-300">
							{$i18n.t('echo.ask_user.other', { defaultValue: 'Other' })}
						</span>
						<input
		id="echo-lib-components-chat-askusercard-1"
		name="echo-lib-components-chat-askusercard-1"
							type="text"
							class="min-w-0 flex-1 rounded border border-gray-200 bg-white px-2 py-1 text-xs text-gray-900 outline-hidden dark:border-gray-700 dark:bg-gray-900 dark:text-gray-100"
							placeholder={$i18n.t('echo.ask_user.other_placeholder', {
								defaultValue: 'Type your answer'
							})}
							value={otherValue(question)}
							oninput={(e) => updateOther(question, (e.currentTarget as HTMLInputElement).value)}
							onkeydown={(e) => {
								if (e.key === 'Enter') {
									e.preventDefault();
									if (isQuestionValid(question, answers)) advance();
								}
							}}
						/>
					</div>
				{/if}
			</div>

			<div class="flex items-center justify-between gap-2 pt-1">
				<div class="flex items-center gap-1.5">
					<button
						type="button"
						class="h-7 rounded-lg px-2.5 text-xs text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-100"
						onclick={() => {
							show = false;
							onCancel();
						}}
					>
						{$i18n.t('echo.common.cancel')}
					</button>
					{#if questions.length > 1}
						<button
							type="button"
							disabled={questionIndex === 0}
							class="h-7 rounded-lg px-2.5 text-xs text-gray-500 hover:text-gray-800 disabled:opacity-40"
							onclick={() => (questionIndex -= 1)}
						>
							{$i18n.t('echo.ask_user.previous', { defaultValue: 'Previous' })}
						</button>
					{/if}
				</div>
				{#if questionIndex < questions.length - 1}
					<button
						type="button"
						class="h-7 rounded-lg bg-gray-900 px-2.5 text-xs text-white hover:bg-black dark:bg-gray-100 dark:text-gray-900"
						onclick={() => (questionIndex += 1)}
					>
						{$i18n.t('echo.ask_user.next', { defaultValue: 'Next' })}
					</button>
				{:else}
					<button
						type="button"
						disabled={!complete}
						class="h-7 rounded-lg bg-gray-900 px-2.5 text-xs text-white hover:bg-black disabled:opacity-40 dark:bg-gray-100 dark:text-gray-900"
						onclick={() => submit()}
					>
						{$i18n.t('echo.ask_user.submit', { defaultValue: 'Submit' })}
					</button>
				{/if}
			</div>
		</div>
	</section>
{/if}
