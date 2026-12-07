// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
import { get } from 'svelte/store';
import { echoRequestJson, getEchoToken } from '$lib/apis/echo';
import i18n from '$lib/i18n';

export interface EchoChannelInvitableUser {
	id: string;
	name: string;
	gender: string;
	profile_image_url: string;
}

export interface EchoChannelSummary {
	channel_id: string;
	title: string;
	master_uid: string;
	master_name: string;
	echo0_mode: 'mention' | 'autonomous' | string;
	member_count: number;
	my_echo_number: number | null;
	is_echo_active: boolean;
	updated_at: number;
	unread?: boolean;
	mention_unread?: boolean;
	last_message_at?: number | null;
}

export interface EchoChannelInviteItem {
	channel_id: string;
	title: string;
	master_uid: string;
	master_name: string;
	invited_at: number | null;
	member_count: number;
}

export interface EchoChannelMemberPublic {
	user_id: string;
	name: string;
	gender: string;
	profile_image_url: string;
	role: 'master' | 'member' | string;
	status: 'pending' | 'joined' | 'declined' | string;
	echo_number: number | null;
	is_echo_active: boolean;
}

export interface EchoChannelMemberSelf {
	user_id: string;
	role: 'master' | 'member' | string;
	status: 'pending' | 'joined' | 'declined' | string;
	echo_number: number | null;
	partner_chat_id: string | null;
	is_echo_active: boolean;
	invited_at: number | null;
	updated_at: number | null;
}

export interface EchoChannelEcho0Config {
	echo0_mode: 'mention' | 'autonomous' | string;
}

export interface EchoChannelState {
	channel_id: string;
	title: string;
	master_uid: string;
	created_at: number;
	updated_at: number;
	echo0_config: EchoChannelEcho0Config;
	members: EchoChannelMemberPublic[];
	my_member: EchoChannelMemberSelf | null;
}

export interface EchoPartnerWhisper {
	id: string;
	rationale: string;
	proposed_message: string;
	created_at: number;
	status: 'pending' | string;
	source?: string;
}

export interface EchoChannelsListResponse {
	channels: EchoChannelSummary[];
	invites: EchoChannelInviteItem[];
}

export interface EchoChannelSettingsUpdate {
	echo0_mode?: 'mention' | 'autonomous' | string;
	is_echo_active?: boolean;
}

export interface EchoPostChannelMessagePayload {
	content: string;
	parent_id?: string | null;
	reply_to_id?: string | null;
	files?: Record<string, any>[] | null;
}

export interface EchoPostChannelMessageResponse {
	status: string;
	channel_id: string;
	message_id: string;
	direct_trigger_echo0: boolean;
}

export interface EchoChannelPartnerMessage {
	id: string;
	parentId?: string | null;
	childrenIds?: string[];
	role: 'user' | 'assistant' | string;
	model?: string;
	content: string;
	output?: Record<string, any>[];
	error?: any;
	done?: boolean;
	timestamp?: number;
	user_id?: string;
	meta?: {
		partner_action?: string;
		hidden_prompt?: boolean;
		display_label?: string;
		[key: string]: any;
	};
	[key: string]: any;
}

export interface EchoPartnerStateResponse {
	channel_id: string;
	partner_chat_id: string;
	echo_number: number;
	messages: EchoChannelPartnerMessage[];
	active_whisper: EchoPartnerWhisper | null;
}

export interface EchoPartnerInteractPayload {
	action: 'publish' | 'dismiss' | 'reply' | 'draft';
	whisper_id?: string;
	content?: string;
}

export interface EchoPartnerInteractResponse {
	status: string;
	channel_id: string;
	whisper_id?: string;
	message_id?: string;
	echo_number?: number;
	partner_chat_id?: string;
	reply?: string;
	whisper?: EchoPartnerWhisper | null;
}

export const listEchoChannels = async (
	token: string = getEchoToken()
): Promise<EchoChannelsListResponse> => {
	const res = await echoRequestJson<EchoChannelsListResponse>(
		'/channels/',
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.channels_list_error')
	);
	return {
		channels: Array.isArray(res?.channels) ? res.channels : [],
		invites: Array.isArray(res?.invites) ? res.invites : []
	};
};

export const listEchoInvitableUsers = async (
	token: string = getEchoToken(),
	query = ''
): Promise<EchoChannelInvitableUser[]> => {
	const qs = query.trim() ? `?q=${encodeURIComponent(query.trim())}` : '';
	const res = await echoRequestJson<{ users?: EchoChannelInvitableUser[] }>(
		`/channels/users${qs}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.channels_users_error')
	);
	return Array.isArray(res?.users) ? res.users : [];
};

export const createEchoChannel = async (
	token: string,
	payload: {
		title: string;
		invite_user_ids?: string[];
		echo0_mode?: 'mention' | 'autonomous' | string;
	}
): Promise<EchoChannelState> =>
	echoRequestJson<EchoChannelState>(
		'/channels/create',
		token,
		{ method: 'POST', body: JSON.stringify(payload) },
		get(i18n).t('echo.api.channel_create_error')
	);

export const getEchoChannelState = async (
	token: string,
	channelId: string
): Promise<EchoChannelState> =>
	echoRequestJson<EchoChannelState>(
		`/channels/${encodeURIComponent(channelId)}`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.channel_state_error')
	);

export const inviteEchoChannelMembers = async (
	token: string,
	channelId: string,
	userIds: string[]
): Promise<EchoChannelState> =>
	echoRequestJson<EchoChannelState>(
		`/channels/${encodeURIComponent(channelId)}/invite`,
		token,
		{ method: 'POST', body: JSON.stringify({ user_ids: userIds }) },
		get(i18n).t('echo.api.channel_invite_error')
	);

export const respondEchoChannelInvite = async (
	token: string,
	channelId: string,
	accept: boolean
): Promise<EchoChannelState | { status: string; channel_id: string }> =>
	echoRequestJson<EchoChannelState | { status: string; channel_id: string }>(
		`/channels/${encodeURIComponent(channelId)}/respond`,
		token,
		{ method: 'POST', body: JSON.stringify({ accept }) },
		get(i18n).t('echo.api.channel_respond_error')
	);

export const updateEchoChannelSettings = async (
	token: string,
	channelId: string,
	updates: EchoChannelSettingsUpdate
): Promise<EchoChannelState> =>
	echoRequestJson<EchoChannelState>(
		`/channels/${encodeURIComponent(channelId)}/settings`,
		token,
		{ method: 'PATCH', body: JSON.stringify(updates) },
		get(i18n).t('echo.api.channel_settings_error')
	);

export const leaveEchoChannel = async (
	token: string,
	channelId: string
): Promise<{ status: string; channel_id: string; user_id: string }> =>
	echoRequestJson<{ status: string; channel_id: string; user_id: string }>(
		`/channels/${encodeURIComponent(channelId)}/leave`,
		token,
		{ method: 'POST' },
		get(i18n).t('echo.api.channel_leave_error')
	);

export const removeEchoChannelMember = async (
	token: string,
	channelId: string,
	userId: string
): Promise<{ status: string; channel_id: string; user_id: string }> =>
	echoRequestJson<{ status: string; channel_id: string; user_id: string }>(
		`/channels/${encodeURIComponent(channelId)}/members/${encodeURIComponent(userId)}`,
		token,
		{ method: 'DELETE' },
		get(i18n).t('echo.api.channel_remove_member_error')
	);

export const deleteEchoChannel = async (
	token: string,
	channelId: string
): Promise<{ status: string; channel_id: string }> =>
	echoRequestJson<{ status: string; channel_id: string }>(
		`/channels/${encodeURIComponent(channelId)}`,
		token,
		{ method: 'DELETE' },
		get(i18n).t('echo.api.channel_delete_error')
	);

export const postEchoChannelMessage = async (
	token: string,
	channelId: string,
	payload: EchoPostChannelMessagePayload
): Promise<EchoPostChannelMessageResponse> =>
	echoRequestJson<EchoPostChannelMessageResponse>(
		`/channels/${encodeURIComponent(channelId)}/messages`,
		token,
		{ method: 'POST', body: JSON.stringify(payload) },
		get(i18n).t('echo.api.channel_message_error')
	);

export const getEchoPartnerState = async (
	token: string,
	channelId: string
): Promise<EchoPartnerStateResponse> =>
	echoRequestJson<EchoPartnerStateResponse>(
		`/channels/${encodeURIComponent(channelId)}/partner`,
		token,
		{ method: 'GET' },
		get(i18n).t('echo.api.channel_partner_state_error')
	);

export const interactEchoPartner = async (
	token: string,
	channelId: string,
	payload: EchoPartnerInteractPayload
): Promise<EchoPartnerInteractResponse> =>
	echoRequestJson<EchoPartnerInteractResponse>(
		`/channels/${encodeURIComponent(channelId)}/partner/interact`,
		token,
		{ method: 'POST', body: JSON.stringify(payload) },
		get(i18n).t('echo.api.channel_partner_interact_error')
	);

export const markEchoChannelRead = async (
	token: string,
	channelId: string
): Promise<{ status: string; channel_id: string; last_read_at: number }> =>
	echoRequestJson<{ status: string; channel_id: string; last_read_at: number }>(
		`/channels/${encodeURIComponent(channelId)}/read`,
		token,
		{ method: 'POST' },
		get(i18n).t('echo.api.channel_read_error')
	);
