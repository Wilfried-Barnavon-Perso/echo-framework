// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

const USER_MENTION_RE = /<@U:([^|>]+)(?:\|[^>]+)?>/g;

export const shouldNotifyChannelMessage = (
	isMuted: boolean,
	content: string,
	userId: string
): boolean =>
	!isMuted || Array.from(content.matchAll(USER_MENTION_RE)).some((match) => match[1] === userId);
