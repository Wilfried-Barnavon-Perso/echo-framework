// Stable control IDs describe user actions or preferences, not component locations.
export const CONTROL_LABELS = {
	'chat.capture': 'Capture',
	'chat.attach_webpage': 'Attach Webpage',
	'chat.attach_files': 'Attach Files',
	'chat.attach_notes': 'Attach Notes',
	'chat.attach_knowledge': 'Attach Knowledge',
	'chat.reference_chats': 'Reference Chats',
	// Extraction hints: these keys are translated through CONTROL_LABELS[id].
	// t('settings.admin.interface.visibility.selectedTools.label')
	// t('settings.admin.interface.visibility.selectedFilters.label')
	// t('settings.admin.interface.visibility.selectedWebSearch.label')
	// t('settings.admin.interface.visibility.selectedImageGeneration.label')
	// t('settings.admin.interface.visibility.selectedCodeInterpreter.label')
	'chat.selected_tools': 'settings.admin.interface.visibility.selectedTools.label',
	'chat.selected_filters': 'settings.admin.interface.visibility.selectedFilters.label',
	'chat.selected_web_search': 'settings.admin.interface.visibility.selectedWebSearch.label',
	'chat.selected_image_generation':
		'settings.admin.interface.visibility.selectedImageGeneration.label',
	'chat.selected_code_interpreter':
		'settings.admin.interface.visibility.selectedCodeInterpreter.label',
	'chat.settings_command': '/settings',
	'chat.usage': 'settings.admin.models.capabilities.usage.label',
	'chat.merge': 'Merge Responses',
	'chat.fork': 'Fork chat',
	'chat.archive': 'Archive',
	'chat.tags': 'Tags',
	'models.set_default': 'Set as default',
	'models.pin': 'Keep in Sidebar',
	'settings.usage': 'settings.personal.usage.title',
	'settings.speech_to_text_engine': 'settings.personal.audio.speechToTextEngine.label',
	'settings.text_to_speech_engine': 'settings.personal.audio.textToSpeechEngine.label',
	'settings.user_location': 'settings.personal.interface.allowUserLocation.label',
	'settings.chat_bubble': 'settings.personal.interface.chatBubbleUi.label',
	'settings.widescreen': 'settings.personal.interface.widescreenMode.label',
	'settings.floating_action_buttons': 'settings.personal.interface.floatingQuickActions.label',
	'settings.rich_text_input': 'settings.personal.interface.richTextInputForChat.label',
	'settings.large_text_as_file': 'settings.personal.interface.pasteLargeTextAsFile.label'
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

export const isControlVisible = (id: ControlId, { user, config }: VisibilityContext) =>
	user?.role === 'admin' || config?.ui?.visibility?.[id] !== false;
