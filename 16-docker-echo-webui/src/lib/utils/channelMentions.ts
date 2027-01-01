// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { get } from 'svelte/store';
import type { Node } from '@tiptap/pm/model';
import type { EditorState } from '@tiptap/pm/state';
import { user } from '$lib/stores';
import { echoActiveChannelStates } from '$lib/stores/echo';

export type MentionItem = {
	type: 'user' | 'model' | 'app' | 'channel';
	id: string;
	label: string;
};

export interface MentionUserSearchResult {
	users: Array<{ id: string; name: string }>;
	total: number;
}

export type MentionUserSearchFn = (
	token: string,
	query: string,
	sort: string,
	order: string,
	page: number
) => Promise<MentionUserSearchResult | null>;

export interface ChannelMentionCandidateOptions {
	users: boolean;
	apps?: boolean;
	models: Array<{ id: string; name: string; direct?: boolean }>;
	channels: Array<{ id: string; name?: unknown; type?: string | null }>;
	searchUsers?: MentionUserSearchFn;
}

const MENTION_PREFIX_MAP: Record<MentionItem['type'], string> = {
	user: 'U',
	model: 'M',
	app: 'A',
	channel: 'C'
};

export const mentionAttributes = (item: MentionItem) => ({
	id: `${MENTION_PREFIX_MAP[item.type]}:${item.id}|${item.label}`,
	label: item.label,
	mentionSuggestionChar: item.type === 'channel' ? '#' : '@'
});

const mentionTextBlocks = (doc: Node) => {
	const blocks: { text: string; pos: number }[] = [];
	doc.descendants((node, pos) => {
		if (node.type.spec.code) return false;
		if (!node.isTextblock) return;
		let text = '';
		node.forEach((child) => {
			text +=
				child.type.name === 'hardBreak'
					? '\n'
					: child.isText &&
						!child.marks.some((mark) => mark.type.spec.code || mark.type.name === 'link')
						? child.text
						: '\ufffc'.repeat(child.nodeSize);
		});
		blocks.push({ text, pos: pos + 1 });
		return false;
	});
	return blocks;
};

export const getMentionUserQueries = (doc: Node): string[] => {
	const queries = new Set<string>();
	for (const { text } of mentionTextBlocks(doc)) {
		for (const match of text.matchAll(
			/<[@#$][^>]*>|(?:^|[\s([{])@([^\s@#<>.,!?;:()[\]{}\ufffc]+)/gu
		)) {
			if (match[1]) queries.add(match[1].toLowerCase());
		}
	}
	return [...queries];
};

export const resolveMentions = (state: EditorState, items: MentionItem[]) => {
	const tr = state.tr;
	const names = new Map<string, Map<string, MentionItem>>();
	for (const item of items) {
		if (!item.label || /[<>|\r\n]/.test(item.label)) continue;
		const attrs = mentionAttributes(item);
		for (const name of [item.label, item.id]) {
			const key = `${attrs.mentionSuggestionChar}${name}`.toLowerCase();
			if (!names.has(key)) names.set(key, new Map());
			names.get(key)!.set(attrs.id, item);
		}
	}
	if (!names.size || !state.schema.nodes.mention) return tr;

	const pattern = new RegExp(
		`<[@#$][^>]*>|(^|[\\s([{])(${[...names.keys()]
			.sort((a, b) => b.length - a.length)
			.map((name) => name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
			.join('|')})(?=$|[\\s.,!?;:)\\]}])`,
		'giu'
	);
	for (const { text, pos } of mentionTextBlocks(state.doc)) {
		for (const match of text.matchAll(pattern)) {
			if (!match[2]) continue;
			const matches = names.get(match[2].toLowerCase());
			if (!matches || matches.size !== 1) continue;
			const item = [...matches.values()][0];
			const from = pos + match.index! + match[1].length;
			tr.replaceWith(
				tr.mapping.map(from),
				tr.mapping.map(from + match[2].length),
				state.schema.nodes.mention.create(
					mentionAttributes(item),
					null,
					state.doc.resolve(from).marks()
				)
			);
		}
	}
	return tr;
};

export const normalizeMentionText = (value: string): string =>
	(value || '')
		.normalize('NFD')
		.replace(/[\u0300-\u036f]/g, '')
		.toLowerCase();

export const buildChannelMentionUsers = (
	members: Array<{ user_id: string; name: string; status?: string }> | null | undefined,
	excludeUserId?: string | null
): MentionItem[] =>
	(members ?? [])
		.filter(
			(member) =>
				member.status === 'joined' &&
				Boolean(member.user_id) &&
				(!excludeUserId || member.user_id !== excludeUserId)
		)
		.map((member) => ({ type: 'user' as const, id: member.user_id, label: member.name }))
		.sort((a, b) => a.label.localeCompare(b.label));

export const getChannelMentionCandidates = async (
	token: string,
	channelId: string,
	queries: string[],
	options: ChannelMentionCandidateOptions
): Promise<MentionItem[]> => {
	const channelState = channelId ? get(echoActiveChannelStates)?.[channelId] : undefined;
	if (channelState) {
		const joinedUsers = buildChannelMentionUsers(channelState.members, get(user)?.id ?? null);
		return [{ type: 'model', id: 'echo_orchestrator', label: 'Écho #0' }, ...joinedUsers];
	}

	const users =
		options.users && options.searchUsers
			? await Promise.all(
					queries.map(async (query) => {
						const found: Array<{ id: string; name: string }> = [];
						for (let page = 1; ; page++) {
							const result = await options.searchUsers!(token, query, 'name', 'asc', page);
							if (!result) throw new Error('Failed to load mention suggestions');
							found.push(...result.users);
							if (!result.users.length || found.length >= result.total) break;
						}
						return found;
					})
				).then((results) => results.flat())
			: [];

	return [
		...users.map((entry) => ({ type: 'user' as const, id: entry.id, label: entry.name })),
		...options.models
			.filter((model) => !model.direct)
			.map((model) => ({ type: 'model' as const, id: model.id, label: model.name })),
		...options.channels
			.filter((channel) => channel.type !== 'dm' && typeof channel.name === 'string')
			.map((channel) => ({ type: 'channel' as const, id: channel.id, label: channel.name as string }))
	];
};
