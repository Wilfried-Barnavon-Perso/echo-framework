// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0
// version: 7.0.0.1

export const CONTROL_LABELS = {
	'chat.capture': 'Capture',
	'chat.attach_webpage': 'Attach Webpage',
	'chat.attach_files': 'Attach Files',
	'chat.reference_chats': 'Reference Chats',
	'chat.selected_tools': 'echo.shell.visibility.selected_tools',
	'chat.selected_filters': 'echo.shell.visibility.selected_filters',
	'chat.selected_web_search': 'echo.shell.visibility.selected_web_search',
	'chat.selected_image_generation': 'echo.shell.visibility.selected_image_generation',
	'chat.selected_code_interpreter': 'echo.shell.visibility.selected_code_interpreter',
	'chat.settings_command': '/settings',
	'chat.usage': 'echo.shell.visibility.chat_usage',
	'chat.merge': 'Merge Responses',
	'chat.fork': 'Fork chat',
	'chat.archive': 'Archive',
	'chat.tags': 'Tags',
	'models.set_default': 'Set as default',
	'models.pin': 'Keep in Sidebar',
	'settings.usage': 'echo.shell.visibility.settings_usage',
	'settings.speech_to_text_engine': 'echo.shell.visibility.stt_engine',
	'settings.text_to_speech_engine': 'echo.shell.visibility.tts_engine',
	'settings.user_location': 'echo.shell.visibility.user_location',
	'settings.chat_bubble': 'echo.shell.visibility.chat_bubble',
	'settings.widescreen': 'echo.shell.visibility.widescreen',
	'settings.floating_action_buttons': 'echo.shell.visibility.floating_actions',
	'settings.rich_text_input': 'echo.shell.visibility.rich_text_input',
	'settings.large_text_as_file': 'echo.shell.visibility.large_text_as_file'
} as const;

export type ControlId = keyof typeof CONTROL_LABELS;
export type Visibility = Partial<Record<ControlId, boolean>>;
export type VisibilityContext = {
	user?: { role?: string } | null;
	config?: { ui?: { visibility?: Visibility } } | null;
};

export const CONTROL_GROUPS = [
	['chat.', 'Chat'],
	['models.', 'Models'],
	['settings.', 'Settings']
] as const;

export const isControlVisible = (id: ControlId, { user, config }: VisibilityContext): boolean =>
	user?.role === 'admin' || config?.ui?.visibility?.[id] !== false;
