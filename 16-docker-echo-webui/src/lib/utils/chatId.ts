// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

import { v4 as uuidv4 } from 'uuid';

const TEMPORARY_CHAT_ID_PREFIX = 'temporary:';
const LEGACY_TEMPORARY_CHAT_ID_PREFIX = 'local:';
const CHANNEL_CHAT_ID_PREFIX = 'channel:';

export const createTemporaryChatId = (sessionId: string | undefined): string => {
	if (!sessionId) throw new Error('Connect before starting a temporary chat');
	return `${TEMPORARY_CHAT_ID_PREFIX}${sessionId}:${uuidv4()}`;
};

export const isTemporaryChatId = (chatId: string | null | undefined): boolean =>
	!!chatId &&
	(chatId.startsWith(TEMPORARY_CHAT_ID_PREFIX) ||
		chatId.startsWith(LEGACY_TEMPORARY_CHAT_ID_PREFIX));

export const isSavedChatId = (chatId: string | null | undefined): boolean =>
	!!chatId && !isTemporaryChatId(chatId) && !chatId.startsWith(CHANNEL_CHAT_ID_PREFIX);
