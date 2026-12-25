// Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 6.57.0.1
import { toast } from 'svelte-sonner';
import { copyToClipboard } from '$lib/utils';

type TranslateFn = (key: string, options?: Record<string, unknown>) => string;

export const isPersistableChatId = (id?: string | null): id is string =>
	Boolean(id && !id.startsWith('local:'));

export const formatChatIdToken = (id: string): string => `chat_id:${id}`;

export const copyChatId = async (
	id: string | null | undefined,
	t: TranslateFn
): Promise<boolean> => {
	if (!isPersistableChatId(id)) {
		return false;
	}
	const token = formatChatIdToken(id);
	const ok = await copyToClipboard(token);
	if (ok) {
		toast.success(t('echo.chat_menu.id_copied', { id: token }));
	} else {
		toast.error(t('echo.chat_menu.id_copy_error'));
	}
	return ok;
};
