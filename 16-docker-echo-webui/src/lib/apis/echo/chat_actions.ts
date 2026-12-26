// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 6.68.22.1
import { get } from 'svelte/store';
import { echoRequestJson, getEchoToken } from '$lib/apis/echo';
import i18n from '$lib/i18n';

export interface ResumeChatRagReport {
	complete: boolean;
	cloned: number;
	eligible: number;
	error: string | null;
}

export interface ResumeChatResponse {
	status: string;
	new_chat_id: string;
	title: string;
	rag_report: ResumeChatRagReport;
}

export interface CompactChatResponse {
	ok: boolean;
	compaction_count?: number;
	compacted_turns?: number;
	keep_recent_turns?: number;
	model_used?: string | null;
	checkpoint_tokens?: number;
	tail_tokens_est?: number;
	reason?: string;
	current_pct?: number;
	threshold_pct?: number;
}

export interface EchoCompactionCheckpoint {
	checkpoint_id: string;
	compaction_count: number;
	pivot_turn_idx: number;
	pivot_msg_id: string | null;
	head_last_msg_id?: string | null;
	tail_anchor_ids?: string[];
	keep_recent_turns?: number;
	checkpoint_tokens?: number;
	branch_index?: number | null;
	created_at: number;
	[key: string]: any;
}

export interface EchoChatWindowResponse {
	messages: Record<string, any>;
	has_older: boolean;
	oldest_loaded_id: string | null;
	checkpoints: EchoCompactionCheckpoint[];
	tree_index: Record<string, any>;
}

export interface EchoMessageDetailsResponse {
	messages: Record<string, any>;
}

export const resumeChatInNewSession = async (
	token: string,
	chatId: string
): Promise<ResumeChatResponse> =>
	echoRequestJson<ResumeChatResponse>(
		`/chats/${encodeURIComponent(chatId)}/resume`,
		token,
		{ method: 'POST' },
		get(i18n).t('echo.api.chat_resume_error')
	);

export const compactChatContext = async (
	token: string,
	chatId: string
): Promise<CompactChatResponse> =>
	echoRequestJson<CompactChatResponse>(
		`/chats/${encodeURIComponent(chatId)}/compact`,
		token,
		{ method: 'POST' },
		get(i18n).t('echo.api.chat_compact_error')
	);

export const getEchoChatWindow = async (
	chatId: string,
	params?: {
		beforeId?: string;
		toCheckpointId?: string;
		targetId?: string;
		limit?: number;
	},
	token: string = getEchoToken()
): Promise<EchoChatWindowResponse> => {
	const searchParams = new URLSearchParams();
	if (params?.beforeId) searchParams.set('before_id', params.beforeId);
	if (params?.toCheckpointId) searchParams.set('to_checkpoint_id', params.toCheckpointId);
	if (params?.targetId) searchParams.set('target_id', params.targetId);
	if (typeof params?.limit === 'number' && params.limit > 0) {
		searchParams.set('limit', String(params.limit));
	}
	const qs = searchParams.toString();
	return echoRequestJson<EchoChatWindowResponse>(
		`/chats/${encodeURIComponent(chatId)}/window${qs ? `?${qs}` : ''}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.chat_window_error')
	);
};

export const fetchEchoMessageDetails = async (
	chatId: string,
	messageIds: string[],
	token: string = getEchoToken()
): Promise<EchoMessageDetailsResponse> =>
	echoRequestJson<EchoMessageDetailsResponse>(
		`/chats/${encodeURIComponent(chatId)}/messages/details`,
		token,
		{
			method: 'POST',
			body: JSON.stringify({ message_ids: messageIds })
		},
		get(i18n).t('echo.api.chat_message_details_error')
	);
