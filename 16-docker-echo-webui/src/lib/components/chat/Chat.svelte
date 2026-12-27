<script lang="ts">
	import { resolveToolApprovalMode } from '$lib/utils/toolPermissions';
	import type { TerminalContext } from '$lib/types';
	import { v4 as uuidv4 } from 'uuid';
	import { toast } from 'svelte-sonner';

	import { getContext, setContext, onDestroy, onMount, tick } from 'svelte';
	import { fade } from 'svelte/transition';
	const i18n: Writable<i18nType> = getContext('i18n');

	import { goto, beforeNavigate, afterNavigate } from '$app/navigation';
	import { page } from '$app/stores';

	import { get, writable, type Unsubscriber, type Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { WEBUI_BASE_URL } from '$lib/constants';
	import { getModels } from '$lib/apis';
	import equal from 'fast-deep-equal';

	import {
		chatId,
		config,
		type Model,
		models,
		tags as allTags,
		settings,
		showSidebar,
		WEBUI_NAME,
		banners,
		user,
		socket,
		audioQueue,
		showTabs,
		showCallOverlay,
		temporaryChatEnabled,
		mobile,
		chatTitle,
		tools,
		toolServers,
		terminalServers,
		functions,
		selectedFolder,
		showEmbeds,
		selectedTerminalId,
		showFileNavPath,
		showFileNavDir,
		chatRequestQueues,
		desktopEvent
	} from '$lib/stores';
	import { refreshChatList, refreshFolderChatLists } from '$lib/stores/chatList';

	import { WEBUI_API_BASE_URL } from '$lib/constants';

	import {
		appendChildToWindowedHistory,
		resolveDefaultModelIds,
		convertMessagesToHistory,
		copyToClipboard,
		getMessageContentParts,
		createMessagesList,
		getDeepestChildId,
		sanitizeHistory,
		getPromptVariables,
		processDetails,
		removeAllDetails,
		displayFileHandler,
		getUsageTokenCount,
		isRasterImageContentType
	} from '$lib/utils';
	import { AudioQueue } from '$lib/utils/audio';
	import { RealtimeCall, getBridgeTurnState, type BridgeSubmission } from '$lib/utils/realtime';
	import { acquireWakeLock } from '$lib/utils/wakeLock';
	import { createTemporaryChatId, isTemporaryChatId } from '$lib/utils/chatId';
	import { resumeTemporaryChat } from '$lib/apis';
	import {
		applyResponseStreamEvent,
		getOutputText,
		getPendingAskUserFromMessage,
		setOutputText
	} from './Messages/structuredOutput';

	import {
		addChatMessagesById,
		addTagById,
		archiveChatById,
		createNewChat,
		deleteChatById,
		forkChatById,
		getAllTags,
		getChatById,
		getTagsById,
		importChats,
		resolveChatMessageToolCall,
		updateChatById,
		updateChatParams,
		updateChatFolderIdById
	} from '$lib/apis/chats';
	import {
		compactChatContext,
		fetchEchoMessageDetails,
		getEchoChatWindow,
		type EchoCompactionCheckpoint
	} from '$lib/apis/echo/chat_actions';
	import { getEchoToken, getEchoWmChatSnapshot } from '$lib/apis/echo';
	import { postEchoChannelMessage } from '$lib/apis/echo/channels';
	import {
		echoChatCheckpoints,
		echoCodexDetachedFile,
		echoContextGauge,
		echoPendingInteractions,
		refreshEchoChannelState,
		resolveEchoWmInteraction,
		setEchoCompactionStatus,
		subscribeEchoChatTasks
	} from '$lib/stores/echo';
	import EchoPartnerWhisperBar from '$lib/components/echo/channels/EchoPartnerWhisperBar.svelte';
	import { printIsolatedElement } from '$lib/utils/echoPrint';
	import { resolveTerminalConnection, setCwd, type FilesystemFile } from '$lib/apis/terminal';
	import { generateOpenAIChatCompletion, getErrorMessage } from '$lib/apis/openai';
	import {
		getAndUpdateUserLocation,
		getUserInfoById,
		getUserSettings,
		updateUserSettings
	} from '$lib/apis/users';
	import {
		generateTitle,
		generateTags,
		generateQueries,
		chatAction,
		generateMoACompletion,
		stopTask,
		stopTasksByChatId,
		getTaskIdsByChatId
	} from '$lib/apis';
	import { getTools } from '$lib/apis/tools';
	import { uploadFile } from '$lib/apis/files';
	import { createOpenAITextStream } from '$lib/apis/streaming';
	import { getFunctions } from '$lib/apis/functions';
	import { initiateOAuthRedirect } from '$lib/apis/configs';

	import Banner from '../common/Banner.svelte';
	import MessageInput from '$lib/components/chat/MessageInput.svelte';
	import Messages from '$lib/components/chat/Messages.svelte';
	import Navbar from '$lib/components/chat/Navbar.svelte';
	import ChatTabs from './ChatTabs.svelte';
	import EventConfirmDialog from '../common/ConfirmDialog.svelte';
	import ElicitationDialog from './ElicitationDialog.svelte';
	import DeleteConfirmDialog from '../common/ConfirmDialog.svelte';
	import WebSearchConfirmDialog from '../common/ConfirmDialog.svelte';
	import Placeholder from './Placeholder.svelte';
	import FilesOverlay from './MessageInput/FilesOverlay.svelte';
	import NotificationToast from '../NotificationToast.svelte';
	import Spinner from '../common/Spinner.svelte';
	import Modal from '../common/Modal.svelte';
	import { isEmbedWindow } from '../common/FullHeightIframe.svelte';
	import Tooltip from '../common/Tooltip.svelte';
	import Sidebar from '../icons/Sidebar.svelte';
	import Image from '../common/Image.svelte';
	import XMark from '../icons/XMark.svelte';
	import EmbeddedChatHistoryDropdown from './EmbeddedChatHistoryDropdown.svelte';
	import InputVariablesModal from './MessageInput/InputVariablesModal.svelte';

	export let chatIdProp = '';
	export let embedded = false;
	export let embeddedTitle = '';
	export let embeddedChats = [];
	export let embeddedDraftKey = '';
	export let suggestedPrompts = [];
	export let selectedText = '';
	export let notePageId = '';
	export let noteFiles = [];
	export let onBeforeNoteSubmit: (() => Promise<void>) | null = null;
	export let onInsertToNote: ((content: string) => void) | null = null;
	export let onCloseEmbedded: (() => void) | null = null;
	export let onNewEmbeddedChat: (() => void | Promise<void>) | null = null;
	export let onCreateEmbeddedChat: (() => any | Promise<any>) | null = null;
	export let onSelectEmbeddedChat: ((chatId: string) => void | Promise<void>) | null = null;
	export let onDeleteEmbeddedChat: ((chatId: string) => void | Promise<void>) | null = null;
	export let onEmbeddedChatTitle: ((chatId: string, title: string) => void | Promise<void>) | null =
		null;

	let loading = true;
	$: chatContainerId = embedded ? 'note-chat-container' : 'chat-container';
	$: messageInputDropzoneId = embedded ? 'note-chat-input-dropzone' : 'chat-pane';

	const eventTarget = new EventTarget();

	let messageInput: MessageInput | undefined;
	let messagesRef: Messages | undefined;

	let autoScroll = true;
	let lastScrollTop = 0;
	let isNearTop = true;
	let processing = '';
	let messagesContainerElement: HTMLDivElement;

	let navbarElement;

	let showEventConfirmation = false;
	let pendingUrlActions: { urls: string[]; call: boolean } | null = null;
	let eventConfirmationTitle = '';
	let eventConfirmationMessage = '';
	let eventConfirmationInput = false;
	let eventConfirmationInputPlaceholder = '';
	let eventConfirmationInputValue = '';
	let eventConfirmationInputType = '';
	let eventConfirmationInputOptions: ({ label?: string; value: string } | string)[] = [];
	let eventConfirmationTimeoutMs: number | null = null;
	let eventCallback: (value: any) => void = () => {};
	let eventInteractionId: string | null = null;
	type BrowserInteraction = {
		id: string;
		messageId: string;
		type: string;
		data: any;
		callback: (value: any) => void;
	};
	let browserInteractions: BrowserInteraction[] = [];
	let browserApprovalMode: string | null = null;
	$: wmBrowserInteractions = (($echoPendingInteractions[$chatId] ?? []) as any[]).map(
		(item): BrowserInteraction => ({
			id: item.id,
			messageId: item.messageId,
			type: item.type,
			data: {
				...(item.data ?? {}),
				timeout_ms:
					typeof item.deadlineAt === 'number'
						? Math.max(1000, item.deadlineAt - Date.now())
						: (item.data?.timeout_ms ?? null)
			},
			callback: (val: any) => {
				void resolveEchoWmInteraction(item.id, val);
			}
		})
	);
	$: activeBrowserInteractions = [...wmBrowserInteractions, ...browserInteractions];
	$: browserInteraction = activeBrowserInteractions[0];

	const getCancelledInteractionValue = (interaction: BrowserInteraction) => {
		if (interaction.type === 'confirmation') return false;
		if (interaction.type === 'input') return null;
		return { status: 'cancelled', answers: {} };
	};

	const resolveBrowserInteraction = (interaction: BrowserInteraction, value: any) => {
		if (!activeBrowserInteractions.some((item) => item.id === interaction.id)) return;
		browserInteractions = browserInteractions.filter((item) => item.id !== interaction.id);
		interaction.callback(value);
	};

	const clearLocalBrowserInteractions = () => {
		browserApprovalMode = null;
		browserInteractions = [];
	};

	const cancelBrowserInteractions = () => {
		browserApprovalMode = null;
		for (const interaction of [...activeBrowserInteractions]) {
			resolveBrowserInteraction(interaction, getCancelledInteractionValue(interaction));
		}
	};

	let selectedModels = [''];
	let selectedModelIdx = 0;
	$: selectedModelIdx = Math.max(0, selectedModels.length - 1);
	$: backgroundImage = embedded
		? null
		: ($selectedFolder as { meta?: { background_image_url?: string } } | null)?.meta
				?.background_image_url ||
			atSelectedModel?.info?.meta?.background_image_url ||
			$models.find((model) => model.id === selectedModels[selectedModelIdx])?.info?.meta
				?.background_image_url ||
			($settings?.backgroundImageUrl ?? $config?.license_metadata?.background_image_url);

	let atSelectedModel: Model | undefined;
	let selectedModelIds: string[] = [];
	$: if (atSelectedModel !== undefined) {
		selectedModelIds = [atSelectedModel.id];
	} else {
		selectedModelIds = selectedModels;
	}

	const normalizeSelectedModels = (modelIds: string[] = []) => {
		if (
			modelIds.some(
				(id) =>
					id.startsWith('agent:') && decodeURIComponent(id.split(':')[1]) === $selectedTerminalId
			)
		)
			return modelIds;
		const selected = resolveDefaultModelIds(
			$models,
			modelIds,
			$settings?.models,
			$config?.default_models?.split(',')
		);
		return selected.length ? selected : [''];
	};

	$: {
		const modelSearchParam =
			$page.url.searchParams.get('models') || $page.url.searchParams.get('model');

		if (
			chatIdProp === '' &&
			$models.length > 0 &&
			!selectedModels?.some((modelId) => modelId) &&
			!modelSearchParam
		) {
			const fallbackModels = normalizeSelectedModels(selectedModels);
			if (!equal(fallbackModels, selectedModels)) {
				selectedModels = fallbackModels;
				if (!loading && !modelDefaults) setDefaults();
			}
		}
	}

	$: embeddedHeaderTitle = embeddedTitle || $chatTitle || $i18n.t('Chat');

	let selectedToolIds: string[] = [];
	let selectedFilterIds: string[] = [];
	let pendingOAuthTools: { id: string; name: string; serverId: string; authType: string | null }[] =
		[];

	let imageGenerationEnabled = false;
	let webSearchEnabled = false;
	let codeInterpreterEnabled = false;
	let webSearchActive = false;
	let showWebSearchConfirm = false;
	let pendingWebSearchPrompt: string | null = null;
	let webSearchConfirmed = false;

	// Before webSearchActive, so it sees the new defaults in the same update
	$: if (!loading && modelDefaults && !equal(selectedModelIds, defaultsModelIds)) {
		setDefaults(true);
	}

	$: {
		const currentModels = atSelectedModel?.id ? [atSelectedModel.id] : selectedModels;
		const allModelsSupportWebSearch =
			currentModels.filter(
				(model) => $models.find((m) => m.id === model)?.info?.meta?.capabilities?.web_search ?? true
			).length === currentModels.length;

		webSearchActive = Boolean(
			$config?.features?.enable_web_search &&
			($user?.role === 'admin' || $user?.permissions?.features?.web_search) &&
			(webSearchEnabled ||
				(allModelsSupportWebSearch && ($settings?.webSearch ?? false) === 'always'))
		);
	}

	const openWebSearchConfirm = () => {
		window.setTimeout(() => {
			showWebSearchConfirm = true;
		}, 0);
	};

	const handleWebSearchToggle = (enabled: boolean) => {
		if (enabled && $config?.features?.enable_web_search_confirmation && !webSearchConfirmed) {
			webSearchEnabled = false;
			pendingWebSearchPrompt = null;
			openWebSearchConfirm();
		}
	};

	const resetWebSearchConfirmation = () => {
		webSearchConfirmed = false;
		pendingWebSearchPrompt = null;
		showWebSearchConfirm = false;
	};

	$: if (!webSearchActive) {
		resetWebSearchConfirmation();
	}

	let showCommands = false;

	let generating = false;
	let dragged = false;
	let generationController = null;
	let treeIndex: Record<string, any> | null = null;
	let windowMeta: Record<string, any> | null = null;
	const inFlightMessageDetails = new Set<string>();
	$: activeCheckpoints =
		($chatId && $echoChatCheckpoints[$chatId]) ||
		((windowMeta?.checkpoints as EchoCompactionCheckpoint[] | undefined) ?? []);

	let chat: any = null;
	let tags = [];

	// Non-owners may reply when the sharing mode allows it, but cannot save chat edits.
	$: isChannel = Boolean(chat?.meta?.is_channel);
	$: isShared = chat != null && chat.user_id !== $user?.id && !isChannel;
	$: if ((isShared || isChannel) && $showCallOverlay) showCallOverlay.set(false);
	$: canClone =
		isShared && !isChannel && ($user?.role === 'admin' || ($user?.permissions?.chat?.import ?? true));
	let cloning = false;

	let lastHydratedChannelId = '';
	$: if (isChannel && $chatId && $chatId !== lastHydratedChannelId) {
		lastHydratedChannelId = $chatId;
		void refreshEchoChannelState($chatId);
	} else if (!isChannel) {
		lastHydratedChannelId = '';
	}

	const cloneSharedChat = async () => {
		if (!canClone || isChannel || cloning) return;
		cloning = true;
		try {
			const fullChat = await getChatById(localStorage.token, chat.id, { windowed: false });
			const sourceChat = fullChat?.chat ?? chat.chat;
			const sourceTitle = fullChat?.title ?? chat.title;
			const [copy] = await importChats(localStorage.token, [
				{
					chat: {
						...sourceChat,
						title: $i18n.t('Clone of {{TITLE}}', { TITLE: sourceTitle }),
						originalChatId: chat.id,
						branchPointMessageId: history.currentId
					}
				}
			]);
			if (copy) {
				await goto(`/c/${copy.id}`);
				await refreshChatList(localStorage.token);
			}
		} catch (error) {
			toast.error(`${error}`);
		} finally {
			cloning = false;
		}
	};

	let chatOwner = null;

	const resolveChatOwner = async (userId) => {
		if (chatOwner?.id === userId) {
			return;
		}

		chatOwner = await getUserInfoById(localStorage.token, userId).catch((error) => {
			console.error(error);
			return null;
		});
	};

	$: if (isShared && chat?.user_id) {
		void resolveChatOwner(chat.user_id);
	} else {
		chatOwner = null;
	}

	let chatTasks = [];

	let history: { currentId: string | null; messages: Record<string, any> } = {
		messages: {},
		currentId: null
	};

	let taskIds = null;
	let liveStatus = '';

	$: if (loading || !history.currentId) {
		liveStatus = '';
	} else {
		const currentMsg = history.messages[history.currentId];
		const parentChildren =
			currentMsg?.parentId && history.messages[currentMsg.parentId]?.childrenIds
				? history.messages[currentMsg.parentId].childrenIds
				: [history.currentId];
		const anyGenerating =
			(currentMsg?.role === 'assistant' && currentMsg?.done === false) ||
			parentChildren.some((cid: string) => {
				const sibling = history.messages[cid];
				return sibling?.role === 'assistant' && sibling?.done === false;
			});
		if (anyGenerating) {
			liveStatus = $i18n.t('Generating...');
		} else if (liveStatus) {
			liveStatus = $i18n.t('Response complete');
		}
	}

	// Chat Input
	let prompt = '';
	let chatFiles: any[] = [];
	let files: any[] = [];
	let terminalContext: TerminalContext | null = null;
	const askFile = async (instruction: string, file: FilesystemFile) => {
		if (selectedModels.includes('')) throw new Error($i18n.t('Model not selected'));
		const attachments = [structuredClone(file)];
		if (fullWidthTabs) {
			terminalTabs?.focusMainChat();
			await tick();
			if (!$showCallOverlay) messageInput?.focus({ preventScroll: true });
		}
		const last = history.currentId ? history.messages[history.currentId] : null;
		if (last?.role === 'assistant' && !last.done) {
			chatRequestQueues.update((queues) => ({
				...queues,
				[$chatId]: [
					...(queues[$chatId] ?? []),
					{ id: uuidv4(), prompt: instruction, files: attachments }
				]
			}));
		} else if ((await getChatId(history, attachments)) !== null) {
			await submitPrompt(instruction, attachments);
		}
	};

	let params = {};
	let chatVariables = {};
	let showChatVariablesModal = false;
	let loadedChatIdProp = '';
	let currentDraftKey = '';

	// Chat parameters own the approval mode; chats without an override use the user default.
	$: toolApprovalMode = resolveToolApprovalMode(
		params?.tool_approval_mode ?? $settings?.params?.tool_approval_mode,
		$config?.features?.enable_tool_permissions_auto ?? false
	);

	const handleToolApprovalModeChange = async (mode: string) => {
		const tool_approval_mode = resolveToolApprovalMode(
			mode,
			$config?.features?.enable_tool_permissions_auto ?? false
		);
		browserApprovalMode = tool_approval_mode;
		params = {
			...params,
			tool_approval_mode
		};

		settings.set({
			...$settings,
			params: {
				...($settings?.params ?? {}),
				tool_approval_mode
			}
		});
		await saveParam('tool_approval_mode', tool_approval_mode);
		await updateUserSettings(localStorage.token, { ui: { params: $settings.params } }).catch(
			(err) => {
				console.error('[tool permissions settings]', err);
			}
		);

		if (tool_approval_mode === 'full') {
			if (isTemporaryChatId($chatId)) {
				if (browserApprovalMode !== 'full') return;
				for (const interaction of browserInteractions) {
					if (interaction.data?.tool_call) resolveBrowserInteraction(interaction, true);
				}
				return;
			}
			const messages = [...Object.values(history?.messages ?? {})].reverse() as any[];
			for (const message of messages) {
				if ((message.user_id ?? chat?.user_id ?? $user?.id) !== $user?.id) continue;
				const output = (Array.isArray(message?.output) ? message.output : []) as any[];
				const resultCallIds = new Set(
					output
						.filter((item: any) => item?.type === 'function_call_output' && item?.call_id)
						.map((item: any) => item.call_id)
				);
				const pendingCall = output.find((item: any) => {
					const callId = item?.call_id ?? item?.id;
					return (
						item?.type === 'function_call' &&
						item?.name !== 'ask_user' &&
						(item?.status === 'pending' || item?.status === 'requires_approval') &&
						callId &&
						!resultCallIds.has(callId)
					);
				});
				const callId = pendingCall?.call_id ?? pendingCall?.id;
				if (!message?.id || !callId) {
					continue;
				}

				const res = await resolveChatMessageToolCall(
					localStorage.token,
					$chatId,
					message.id,
					callId,
					'approve'
				).catch(async (error) => {
					toast.error(`${error}`);
					await loadChat();
					return null;
				});
				if (res) onToolCallResolved(res);
				break;
			}
		}
	};

	const findPendingAskUser = (chatHistory) => {
		if (!chatHistory?.messages) {
			return null;
		}
		if (chatHistory.currentId) {
			let cursor: string | null = chatHistory.currentId;
			let steps = 0;
			const visited = new Set<string>();
			while (cursor && !visited.has(cursor) && steps < 12) {
				visited.add(cursor);
				const message = chatHistory.messages[cursor];
				if (!message) break;
				if (
					message.role === 'assistant' &&
					(message.user_id ?? chat?.user_id ?? $user?.id) === $user?.id
				) {
					const pending = getPendingAskUserFromMessage(message);
					if (pending) return pending;
				}
				cursor = message.parentId ?? null;
				steps += 1;
			}
			return null;
		}
		for (const message of Object.values(chatHistory.messages).reverse() as any[]) {
			if ((message.user_id ?? chat?.user_id ?? $user?.id) !== $user?.id) continue;
			const pending = getPendingAskUserFromMessage(message);
			if (pending) return pending;
		}
		return null;
	};

	const messageHasPendingAskUser = (message) => {
		return !!getPendingAskUserFromMessage(message);
	};

	const answerPendingAskUser = async (messageId, callId, answers, timedOut = false) => {
		if (!$chatId || !messageId || !callId) {
			return;
		}

		const res = await resolveChatMessageToolCall(
			localStorage.token,
			$chatId,
			messageId,
			callId,
			'answer',
			{
				answers,
				timed_out: timedOut
			}
		).catch(async (error) => {
			toast.error(`${error}`);
			await loadChat();
		});
		onToolCallResolved(res);
	};

	const rejectPendingAskUser = async (messageId, callId) => {
		if (!$chatId || !messageId || !callId) {
			return;
		}

		const res = await resolveChatMessageToolCall(
			localStorage.token,
			$chatId,
			messageId,
			callId,
			'reject'
		).catch(async (error) => {
			toast.error(`${error}`);
			await loadChat();
		});
		onToolCallResolved(res);
	};

	$: pendingAskUser = findPendingAskUser(history);
	$: savedAskUserPrompt = pendingAskUser
		? {
				show: true,
				questions: Array.isArray(pendingAskUser.args?.questions)
					? pendingAskUser.args.questions
					: [],
				allowOther: pendingAskUser.args?.allow_other !== false,
				timeoutMs: null,
				onConfirm: (value) => {
					void answerPendingAskUser(
						pendingAskUser.message.id,
						pendingAskUser.call.call_id || pendingAskUser.call.id,
						value?.answers ?? {},
						false
					);
				},
				onCancel: () => {
					void rejectPendingAskUser(
						pendingAskUser.message.id,
						pendingAskUser.call.call_id || pendingAskUser.call.id
					);
				}
			}
		: null;

	$: socketAskUserPrompt = ((interaction: BrowserInteraction | undefined) => ({
		id: interaction?.id,
		show: interaction?.type === 'request:user_input',
		questions: interaction?.data?.questions ?? [],
		allowOther: interaction?.data?.allow_other ?? true,
		timeoutMs: interaction?.data?.timeout_ms ?? null,
		onConfirm: (value: any) => interaction && resolveBrowserInteraction(interaction, value),
		onCancel: () =>
			interaction && resolveBrowserInteraction(interaction, { status: 'cancelled', answers: {} })
	}))(browserInteraction);

	const mergeChatVariableSchemas = (modelIds = [], availableModels = []) => {
		const byKey: Record<string, any> = {};
		const conflicts: any[] = [];

		for (const modelId of modelIds.filter(Boolean)) {
			const fields =
				availableModels.find((model) => model.id === modelId)?.info?.meta?.chat_variables_schema
					?.fields ?? [];
			for (const rawField of fields) {
				const field = {
					...rawField,
					type: rawField?.type ?? 'text',
					required: Boolean(rawField?.required)
				};
				if (!field?.key) continue;
				const { required, ...shape } = field;

				const existing = byKey[field.key];
				if (!existing) {
					byKey[field.key] = {
						field,
						modelIds: [modelId],
						shape
					};
					continue;
				}

				if (!equal(existing.shape, shape)) {
					conflicts.push({
						key: field.key,
						modelIds: [...existing.modelIds, modelId]
					});
					continue;
				}

				existing.field = {
					...existing.field,
					required: existing.field.required || field.required
				};
				existing.modelIds.push(modelId);
			}
		}

		return {
			fields: Object.values(byKey).map((item: any) => item.field),
			conflicts
		};
	};

	const hasValue = (value) => value !== undefined && value !== null && value !== '';

	const getChatVariablesForm = (modelIds = [], values = {}, availableModels = []) => {
		const { fields, conflicts } = mergeChatVariableSchemas(modelIds, availableModels);
		const empty =
			fields.length > 0 &&
			fields.every((field) => !hasValue(values?.[field.key]) && !hasValue(field.default));
		const missing = fields.some(
			(field) => field.required && !hasValue(values?.[field.key]) && !hasValue(field.default)
		);
		const variables = fields.reduce(
			(acc, field) => {
				const { key, ...inputField } = field;
				acc[key] = {
					...inputField,
					default: hasValue(values?.[key]) ? values[key] : inputField.default
				};
				return acc;
			},
			{} as Record<string, any>
		);

		return { conflicts, empty, missing, variables };
	};

	const saveChatVariables = async (values) => {
		chatVariables = { ...chatVariables, ...values };
		if (isShared) return;

		if ($chatId && !$temporaryChatEnabled && !isTemporaryChatId($chatId)) {
			const res = await updateChatById(localStorage.token, $chatId, {}, chatVariables).catch(
				(err) => {
					console.error('[chat variables save]', err);
					toast.error($i18n.t('Failed to save chat variables'));
					return null;
				}
			);
			if (res) chat = res;
		}
	};

	const onToolCallResolved = (res) => {
		const newTaskIds = res?.task_ids ?? (res?.task_id ? [res.task_id] : []);
		if (newTaskIds.length > 0) {
			taskIds = [...(taskIds ?? []), ...newTaskIds];
		}
	};

	const mergeFiles = (current, incoming) => {
		const seen = new Set();
		return [...(incoming ?? []), ...(current ?? [])].filter((file) => {
			const key = `${file?.type ?? ''}:${file?.id ?? file?.url ?? file?.name ?? ''}`;
			if (seen.has(key)) return false;
			seen.add(key);
			return true;
		});
	};

	const restoreChatInput = async (storageChatInput: string | null) => {
		if (!storageChatInput || $temporaryChatEnabled) {
			return false;
		}

		try {
			const input = JSON.parse(storageChatInput);
			prompt = input.prompt ?? '';
			messageInput?.setText(prompt);
			files = input.files ?? [];
			selectedToolIds = input.selectedToolIds ?? [];
			selectedFilterIds = input.selectedFilterIds ?? [];
			webSearchEnabled = input.webSearchEnabled ?? false;
			imageGenerationEnabled = input.imageGenerationEnabled ?? false;
			codeInterpreterEnabled = input.codeInterpreterEnabled ?? false;
			// Ignore approval modes in older drafts. Restoring input must not overwrite chat
			// parameters or invoke the change handler, which can save settings and approve tools.
			return true;
		} catch (e) {
			return false;
		}
	};

	const withSelectedText = (text: string) => {
		if (!embedded) return text;
		return (
			text +
			(notePageId ? `\n\nActive note page_id: ${notePageId}` : '') +
			(selectedText?.trim()
				? `\n\nSelected note text for replace_note_content operations:\n${selectedText.trim()}`
				: '')
		);
	};
	const noteChatDebug = (message: string, data: Record<string, unknown> = {}) => {
		if (!embedded) return;
		console.info('[note-chat]', message, {
			chatIdProp,
			activeChatId: $chatId,
			loading,
			...data
		});
	};

	$: if (chatIdProp && chatIdProp !== loadedChatIdProp) {
		noteChatDebug('chatIdProp changed; loading linked chat', {
			previousChatIdProp: loadedChatIdProp
		});
		loadedChatIdProp = chatIdProp;
		navigateHandler();
	}

	$: if (embedded && embeddedDraftKey && embeddedDraftKey !== currentDraftKey) {
		noteChatDebug('embedded draft requested', { embeddedDraftKey });
		currentDraftKey = embeddedDraftKey;
		initEmbeddedDraft();
	}

	let saveControlsTimer;
	$: if (!loading && !$temporaryChatEnabled && $chatId && chatFiles) {
		clearTimeout(saveControlsTimer);
		saveControlsTimer = setTimeout(saveControls, 400);
	}

	let chatLoadController = new AbortController();
	const startChatLoad = () => {
		chatLoadController.abort();
		chatLoadController = new AbortController();
		return chatLoadController.signal;
	};
	onDestroy(() => chatLoadController.abort());
	const navigateHandler = async () => {
		if (!loading && !$temporaryChatEnabled && $chatId && $chatId !== chatIdProp) {
			void saveDraft(getChatInputDraft(), $chatId, false);
		}
		loading = true;
		terminalTabs?.prepareChatSwitch();
		const signal = startChatLoad();
		modelDefaults = null;
		clearLocalBrowserInteractions();
		bridge?.end();
		noteChatDebug('navigateHandler start');
		// Mark the outgoing chat as read before loading the new one.
		// $chatId still holds the previous chat here — loadChat() updates it.
		if ($chatId && $chatId !== chatIdProp && !$temporaryChatEnabled) {
			noteChatDebug('marking outgoing chat read', { outgoingChatId: $chatId });
			updateLastReadAt($chatId);
		}

		clearTimeout(saveControlsTimer);
		await saveControls();
		if (signal.aborted) return;
		loading = true;

		prompt = '';
		messageInput?.setText('');

		files = [];
		selectedToolIds = [];
		selectedFilterIds = [];
		webSearchEnabled = false;
		imageGenerationEnabled = false;
		codeInterpreterEnabled = false;

		if (chatIdProp) {
			await loadChat(signal);
		} else if (!embedded) {
			await goto('/');
		} else {
			loading = false;
		}
	};

	const initEmbeddedDraft = async () => {
		startChatLoad();
		modelDefaults = null;
		terminalContext = null;
		clearTimeout(saveControlsTimer);
		await saveControls();

		if ($chatId && !$temporaryChatEnabled) {
			updateLastReadAt($chatId);
		}

		loading = true;
		loadedChatIdProp = '';
		chat = null;
		tags = [];
		taskIds = null;
		chatTasks = [];
		history = {
			messages: {},
			currentId: null
		};
		params = {};
		chatVariables = {};
		chatFiles = [];
		files = [];
		selectedToolIds = [];
		selectedFilterIds = [];
		webSearchEnabled = false;
		imageGenerationEnabled = false;
		codeInterpreterEnabled = false;
		prompt = '';
		messageInput?.setText('');
		await chatId.set('');
		await chatTitle.set('');

		await setDefaults();
		loading = false;
		await tick();
		messageInput?.focus({ preventScroll: true });
	};

	const onSelect = async (e) => {
		const { type, data } = e;

		if (type === 'prompt') {
			// Handle prompt selection
			messageInput?.setTextHandler(data, async () => {
				if (!($settings?.insertSuggestionPrompt ?? false)) {
					await tick();
					submitHandler(prompt);
				}
			});
		}
	};

	$: if (selectedModels && chatIdProp !== '') {
		saveSessionSelectedModels();
	}

	const saveSessionSelectedModels = () => {
		const selectedModelsString = JSON.stringify(selectedModels);
		if (
			selectedModels.length === 0 ||
			(selectedModels.length === 1 && selectedModels[0] === '') ||
			sessionStorage.selectedModels === selectedModelsString
		) {
			return;
		}
		sessionStorage.selectedModels = selectedModelsString;
		console.log('saveSessionSelectedModels', selectedModels, sessionStorage.selectedModels);
	};

	const continueOAuthRedirect = async () => {
		if (pendingOAuthTools.length === 0) {
			sessionStorage.removeItem('oauthRedirectInProgressToolId');
			return;
		}

		if (chatIdProp) {
			return;
		}

		const nextTool = pendingOAuthTools[0];
		if (sessionStorage.getItem('oauthRedirectInProgressToolId') === nextTool.id) {
			sessionStorage.removeItem('oauthRedirectInProgressToolId');
			return;
		}

		await oauthRedirectHandler(nextTool);
	};

	const resetInput = async () => {
		// Let the $: update finish first, or webSearchActive misses the default-feature writes
		await tick();
		selectedToolIds = [];
		selectedFilterIds = [];
		pendingOAuthTools = [];
		webSearchEnabled = false;
		imageGenerationEnabled = false;
		codeInterpreterEnabled = false;

		if (selectedModelIds.filter((id) => id).length > 0) {
			await setDefaults();
		}
	};

	/** Check whether a terminal ID references an available system or direct terminal. */
	const isTerminalAvailable = (tid: string): boolean => {
		return (
			$config?.features?.enable_tool_servers === true &&
			(($terminalServers ?? []).some((t) => t.id && t.id === tid) ||
				($settings?.terminalServers ?? []).some((s) => s.url === tid))
		);
	};

	$: if (
		$terminalServers !== null &&
		$selectedTerminalId &&
		!isTerminalAvailable($selectedTerminalId)
	) {
		selectedTerminalId.set(null);
	}

	$: if (
		$temporaryChatEnabled &&
		($terminalServers ?? []).some(
			(t) => t.id && t.id === $selectedTerminalId && t.contexts?.chat?.context_id === 'chat_id'
		)
	) {
		selectedTerminalId.set(null);
	}

	let lastTerminalSelector: string | null = null;
	let agentDiscovery = 0;
	const refreshAgentModels = async () => {
		const generation = ++agentDiscovery;
		try {
			const available = await getModels(
				localStorage.token,
				$config?.features?.enable_direct_connections ? ($settings?.directConnections ?? null) : null
			);
			if (generation === agentDiscovery) {
				models.set(available);
				const remaining = selectedModels.filter(
					(id) => !id.startsWith('agent:') || available.some((model) => model.id === id)
				);
				selectedModels =
					remaining.length || equal(remaining, selectedModels)
						? remaining
						: normalizeSelectedModels(remaining);
			}
		} catch (error) {
			console.error('Agent model discovery failed', error);
		}
	};
	$: if ($selectedTerminalId !== lastTerminalSelector) {
		if (terminalContext?.terminalId !== $selectedTerminalId) terminalContext = null;
		lastTerminalSelector = $selectedTerminalId;
		void refreshAgentModels();
	}

	const applyFolderTerminal = (folder: any) => {
		if (!folder) return;
		const terminalId = folder.data?.terminal_id || null;
		selectedTerminalId.set(terminalId);
		terminalContext = terminalId
			? { terminalId, currentDirectory: folder.data?.working_directory ?? '' }
			: null;
	};

	let defaultsModelIds: string[] = [];
	let modelDefaults: Record<string, any> | null = null;
	let settingDefaults: Promise<void> | null = null;

	const setDefaults = async (preserveSelections = false) => {
		const id = $chatId;
		while (settingDefaults) await settingDefaults;
		let resolveDefaults = () => {};
		settingDefaults = new Promise<void>((resolve) => (resolveDefaults = resolve));

		try {
			const modelIds = atSelectedModel ? [atSelectedModel.id] : [...selectedModels];
			await Promise.all([
				!$tools
					? getTools(localStorage.token)
							.then((res) => tools.set(res))
							.catch((err) => {
								console.error('[setDefaults] Failed to load tools', err);
							})
					: Promise.resolve(),
				!$functions
					? getFunctions(localStorage.token)
							.then((res) => functions.set(res))
							.catch((err) => {
								console.error('[setDefaults] Failed to load functions', err);
							})
					: Promise.resolve()
			]);
			if ($tools === null || $functions === null) return;
			if (
				id !== $chatId ||
				!equal(modelIds, atSelectedModel ? [atSelectedModel.id] : selectedModels)
			)
				return;

			const currentModels: any[] = modelIds.map((id) => $models.find((model) => model.id === id));
			if (!currentModels.length || currentModels.some((model) => !model)) return;
			const supports = (feature: string) =>
				currentModels.every((model) => model.info?.meta?.capabilities?.[feature] ?? true);
			const featureAvailable = (feature: 'web_search' | 'image_generation' | 'code_interpreter') =>
				supports(feature) &&
				$config?.features?.[`enable_${feature}`] &&
				($user?.role === 'admin' || $user?.permissions?.features?.[feature]);
			const defaultFeature = (feature: 'web_search' | 'image_generation' | 'code_interpreter') =>
				featureAvailable(feature) &&
				currentModels.every((model) => model.info?.meta?.defaultFeatureIds?.includes(feature));
			const folderTerminalId = !history.currentId ? $selectedFolder?.data?.terminal_id : null;
			const terminalId =
				!history.currentId && $selectedFolder
					? folderTerminalId
					: currentModels[0]?.info?.meta?.terminalId;
			const defaults: Record<string, any> = {
				selectedToolIds: [
					...new Set(
						currentModels.flatMap(
							(model) =>
								model.info?.meta?.toolIds?.filter(
									(id: string) =>
										selectedToolIds.includes(id) || ($tools as any[]).some((tool) => tool.id === id)
								) ??
								($settings as any)?.tools ??
								[]
						)
					)
				],
				selectedFilterIds: [
					...new Set(currentModels.flatMap((model) => model.info?.meta?.defaultFilterIds ?? []))
				],
				webSearchEnabled: !!defaultFeature('web_search'),
				imageGenerationEnabled: !!defaultFeature('image_generation'),
				codeInterpreterEnabled: !!defaultFeature('code_interpreter'),
				terminalId:
					terminalId &&
					isTerminalAvailable(terminalId) &&
					(folderTerminalId ||
						currentModels.every((model) => model.info?.meta?.terminalId === terminalId))
						? terminalId
						: $selectedTerminalId
			};

			if (preserveSelections) {
				const current: Record<string, any> = {
					selectedToolIds: [...selectedToolIds, ...pendingOAuthTools.map((tool) => tool.id)],
					selectedFilterIds,
					webSearchEnabled,
					imageGenerationEnabled,
					codeInterpreterEnabled,
					terminalId: $selectedTerminalId
				};
				if (!modelDefaults) {
					modelDefaults = structuredClone(defaults);
					defaultsModelIds = modelIds;
				}
				for (const key of Object.keys(defaults)) {
					const previous = modelDefaults[key];
					if (Array.isArray(previous)) {
						const added = current[key].filter((id: string) => !previous.includes(id));
						const removed = previous.filter((id: string) => !current[key].includes(id));
						// Keep deselected defaults in the baseline so later presets cannot re-enable them.
						modelDefaults[key] = [
							...new Set([...removed, ...defaults[key].filter((id: string) => !added.includes(id))])
						];
						defaults[key] = [
							...new Set([...defaults[key].filter((id: string) => !removed.includes(id)), ...added])
						];
					} else if (
						(key !== 'terminalId' || equal(modelIds, defaultsModelIds)) &&
						current[key] !== previous
					) {
						defaults[key] = current[key];
					} else {
						modelDefaults[key] = defaults[key];
					}
				}
			} else {
				modelDefaults = structuredClone(defaults);
			}

			defaults.selectedFilterIds = defaults.selectedFilterIds.filter((id: string) =>
				currentModels.every((model) =>
					model.filters?.some((filter: { id: string }) => filter.id === id)
				)
			);
			defaults.webSearchEnabled &&= !!featureAvailable('web_search');
			defaults.imageGenerationEnabled &&= !!featureAvailable('image_generation');
			defaults.codeInterpreterEnabled &&= !!featureAvailable('code_interpreter');
			if (
				defaults.terminalId !== 'echo-coding-worker' &&
				!currentModels.some((model) => model.info?.meta?.capabilities?.terminal ?? true)
			) {
				defaults.terminalId = null;
			}
			if (defaults.terminalId) defaults.codeInterpreterEnabled = false;
			defaultsModelIds = modelIds;
			({
				selectedToolIds,
				selectedFilterIds,
				webSearchEnabled,
				imageGenerationEnabled,
				codeInterpreterEnabled
			} = defaults);
			selectedTerminalId.set(defaults.terminalId);

			pendingOAuthTools = [];
			selectedToolIds = selectedToolIds.filter((id) => {
				const tool = ($tools as any[]).find((tool) => tool.id === id);
				if (tool?.authenticated !== false) return true;
				const parts = id.split(':');
				pendingOAuthTools.push({
					id,
					name: tool.name ?? id,
					serverId: parts.at(-1) ?? id,
					authType: parts.length > 1 ? (parts[0] === 'server' ? parts[1] : parts[0]) : null
				});
				return false;
			});
			await continueOAuthRedirect();
		} finally {
			settingDefaults = null;
			resolveDefaults();
		}
	};

	let revealedSearchMessage = '';
	$: if (
		!embedded &&
		!loading &&
		messagesRef &&
		chat &&
		chat.id === $page.params.id &&
		(!fullWidthTabs || mainChatActive)
	) {
		const target = $page.url.searchParams.get('message');
		const key = `${chat.id}:${target}`;
		if (target && history.messages[target] && key !== revealedSearchMessage) {
			revealedSearchMessage = key;
			autoScroll = false;
			history.currentId = getDeepestChildId(history, target);
			tick().then(() => messagesRef?.scrollToMessage(target));
		} else if (!target) revealedSearchMessage = '';
	}

	const showMessage = async (message, scroll = true, save = true) => {
		const _chatId = JSON.parse(JSON.stringify($chatId));
		let _messageId = JSON.parse(JSON.stringify(message.id));

		history.currentId = getDeepestChildId(history, _messageId);

		await tick();

		if (($settings?.scrollOnBranchChange ?? true) && scroll) {
			const messageElement = document.getElementById(`message-${message.id}`);
			if (messageElement) {
				messageElement.scrollIntoView({ behavior: 'smooth', block: 'start' });
			}
		}

		await tick();
		await tick();
		await tick();

		if (save) {
			saveChatHandler(_chatId, history);
		}
	};

	const updateLastReadAt = (id) => {
		$socket?.emit('events:chat', {
			chat_id: id,
			data: { type: 'last_read_at' }
		});
	};

	const terminalEventHandler = (type: string, data: any, message: any) => {
		const attachment = history.messages[message?.parentId]?.files?.find(
			(file: any) => file.type === 'filesystem'
		);
		if (attachment) {
			if (attachment.terminal_id && attachment.terminal_id !== $selectedTerminalId) return;
			if (type === 'terminal:display_file' && terminalContext?.file?.path === data.path)
				showFileNavDir.set(data.path);
			return;
		}
		if (type === 'terminal:display_file') {
			if (!data?.path) return;
			displayFileHandler(data.path, { showTabs, showFileNavPath }, { page: data?.page });
		} else if (type === 'terminal:write_file' || type === 'terminal:replace_file_content') {
			if (!data?.path) return;
			showFileNavDir.set(data.path);
		} else if (type === 'terminal:run_command' && !terminalContext?.file) {
			showFileNavDir.set('/');
		}
	};

	let joinedChatId = '';
	let liveParticipants: { id: string; name: string }[] = [];
	const clearPresence = () => (liveParticipants = []);
	let chatRefresh: { id: string; promise: Promise<void> } | null = null;
	let typingUsers: { id: string; name: string }[] = [];
	let typingUsersTimeout: Record<string, ReturnType<typeof setTimeout>> = {};
	let lastTypingEmit = 0;

	const emitTyping = (typing: boolean) => {
		if (!$socket?.connected || !joinedChatId) return;
		if (typing && (joinedChatId !== $chatId || (isShared && chat?.chat?.share_mode !== 'continue')))
			return;
		if (typing ? Date.now() - lastTypingEmit < 2000 : !lastTypingEmit) return;
		lastTypingEmit = typing ? Date.now() : 0;
		$socket.emit('events:chat', {
			chat_id: joinedChatId,
			data: { type: 'typing', data: { typing } }
		});
	};

	const removeTypingUser = (id: string) => {
		clearTimeout(typingUsersTimeout[id]);
		delete typingUsersTimeout[id];
		typingUsers = typingUsers.filter((user) => user.id !== id);
	};

	const clearTyping = () => {
		emitTyping(false);
		Object.values(typingUsersTimeout).forEach(clearTimeout);
		typingUsersTimeout = {};
		typingUsers = [];
		lastTypingEmit = 0;
	};
	$: if (!prompt.trim()) emitTyping(false);

	const mergeChatMessages = (
		incoming: typeof history,
		baseline: Record<string, any> | null = null
	) => {
		const currentId = history.currentId;
		const next = incoming?.messages ?? {};
		// An edited prompt adds a sibling; other viewers should keep their selected branch.
		const hasNewBranch = Object.values(next).some(
			(message: any) =>
				message.role === 'user' &&
				!history.messages[message.id] &&
				Object.values(history.messages).some(
					(existing: any) => existing.role === 'user' && existing.parentId === message.parentId
				)
		);
		const follow =
			!hasNewBranch &&
			!generating &&
			!(
				taskIds?.length &&
				Object.values(history.messages).some(
					(message: any) =>
						message.role === 'assistant' &&
						message.done === false &&
						(message.user_id ?? chat?.user_id) === $user?.id
				)
			) &&
			Object.keys(next).some((id) => !history.messages[id]);
		for (const [id, message] of Object.entries(next) as [string, any][]) {
			const local = history.messages[id];
			const ownActive =
				local?.done === false &&
				(local.user_id ?? chat?.user_id) === $user?.id &&
				(taskIds?.length || generating);
			if (!local || (!ownActive && (!baseline || baseline[id] === local))) {
				const preserveHydratedLazy =
					Boolean(local && !local._echoLazyDetails && message?._echoLazyDetails);
				history.messages[id] = {
					...local,
					...message,
					...(preserveHydratedLazy
						? {
								content: local.content,
								output: local.output,
								_echoLazyDetails: false
							}
						: {})
				};
				// Keep recovered replies finished unless their task is active or has been replaced.
				if (
					local?.done === true &&
					message.done === false &&
					local.meta?.task_id &&
					local.meta.task_id === message.meta?.task_id &&
					!taskIds?.includes(local.meta.task_id)
				) {
					history.messages[id].done = true;
				}
			}
			if (local) {
				history.messages[id] = {
					...history.messages[id],
					childrenIds: [...new Set([...(local.childrenIds ?? []), ...(message.childrenIds ?? [])])]
				};
			}
		}
		if ((!currentId || follow) && incoming.currentId && next[incoming.currentId]) {
			history.currentId = incoming.currentId;
			autoScrollToBottom();
		}
		history = history;
	};

	const refreshChat = () => {
		const id = $chatId;
		if (!id || $temporaryChatEnabled) return Promise.resolve();
		if (chatRefresh?.id === id) return chatRefresh.promise;
		const baseline = { ...history.messages };
		const signal = chatLoadController.signal;
		const promise = (async () => {
			try {
				const fresh = await getChatById(localStorage.token, id, { signal, windowed: true });
				if ($chatId !== id || joinedChatId !== id || signal.aborted) return;
				chat = fresh;
				chatTasks = fresh?.tasks ?? [];
				if (fresh?.tree_index) treeIndex = fresh.tree_index;
				if (fresh?.window_meta) {
					const prevOldestId = windowMeta?.oldest_loaded_id;
					const keepExpandedWindow = Boolean(
						prevOldestId &&
							history?.messages?.[prevOldestId] &&
							!fresh?.chat?.history?.messages?.[prevOldestId]
					);
					windowMeta = keepExpandedWindow
						? {
								...fresh.window_meta,
								oldest_loaded_id: prevOldestId,
								has_older: Boolean(windowMeta?.has_older)
							}
						: fresh.window_meta;
					if (Array.isArray(fresh.window_meta?.checkpoints)) {
						echoChatCheckpoints.update((all) => ({
							...all,
							[id]: fresh.window_meta.checkpoints
						}));
					}
				}
				mergeChatMessages(fresh.chat.history, baseline);
				sanitizeHistory(history, treeIndex);
			} catch (error) {
				if ($chatId === id && joinedChatId === id && !signal.aborted) {
					clearPresence();
					chat = null;
					history = { messages: {}, currentId: null };
					if (!embedded) await goto('/');
				}
			} finally {
				if (chatRefresh?.id === id) chatRefresh = null;
			}
		})();
		chatRefresh = { id, promise };
		return promise;
	};

	const syncChatRoom = (socket: typeof $socket, id: string, temporary: boolean) => {
		const next = socket?.connected && id && !temporary && !isTemporaryChatId(id) ? id : '';
		if (next === joinedChatId) return;
		clearTyping();
		clearPresence();
		if (joinedChatId && socket?.connected)
			socket.emit('events:chat', { chat_id: joinedChatId, data: { type: 'leave' } });
		joinedChatId = next;
		const connectionId = socket?.id;
		if (next && socket)
			socket.emit('events:chat', { chat_id: next, data: { type: 'join' } }, (accepted: boolean) => {
				if (!socket.connected || socket.id !== connectionId || $chatId !== next) return;
				if (!accepted) clearPresence();
				// A refused join can mean access was lost; the refresh then sends the reader home.
				void refreshChat();
			});
	};
	$: syncChatRoom($socket, $chatId, $temporaryChatEnabled);

	const chatEventHandler = async (event, cb) => {
		if (isTemporaryChatId(event.chat_id) && event.chat_id !== $chatId) return;
		if (event?.data?.type === 'chat:presence') {
			if (!$socket?.connected || event.chat_id !== $chatId || event.chat_id !== joinedChatId)
				return;
			liveParticipants = (event.data.data?.users ?? []).filter(
				(person: { id: string; name: string }) => person.id !== $user?.id
			);
			return;
		}
		console.log(event);
		if (event.shared && event.user_id === $user?.id && event.data?.type !== 'chat:messages') return;
		// The first event can identify a new chat before the HTTP response arrives.
		if (!$chatId && event.chat_id && history.messages[event.message_id]) {
			chatId.set(event.chat_id);
		}
		const interactionType = event?.data?.type;
		const interactionData = event?.data?.data;
		if (interactionType === 'request:interaction:done') {
			if (eventInteractionId && eventInteractionId === interactionData?.interaction_id) {
				showEventConfirmation = false;
				eventConfirmationTimeoutMs = null;
				eventInteractionId = null;
			}
			browserInteractions = browserInteractions.filter(
				(item) => item.id !== interactionData?.interaction_id
			);
			return;
		}
		if (
			interactionType === 'request:user_input' ||
			interactionType === 'request:elicitation' ||
			interactionType === 'confirmation' ||
			interactionType === 'input'
		) {
			if (!cb) return;
			if (event.chat_id !== $chatId) {
				return;
			}
			if (
				interactionData?.tool_call &&
				isTemporaryChatId(event.chat_id) &&
				browserApprovalMode === 'full'
			) {
				cb(true);
				return;
			}
			const interactionId = interactionData?.interaction_id ?? uuidv4();
			const nextInteraction: BrowserInteraction = {
				id: interactionId,
				messageId: event.message_id,
				type: interactionType,
				data: interactionData,
				callback: cb
			};
			const existingIdx = browserInteractions.findIndex((item) => item.id === interactionId);
			if (existingIdx >= 0) {
				browserInteractions = browserInteractions.map((item, idx) =>
					idx === existingIdx ? nextInteraction : item
				);
			} else {
				browserInteractions = [...browserInteractions, nextInteraction];
			}
			return;
		}

		if (event.chat_id === $chatId) {
			await tick();
			const type = event?.data?.type ?? null;
			if (type === 'typing') {
				const sender = event.user;
				if (
					!sender?.id ||
					sender.id === $user?.id ||
					(isShared && chat?.chat?.share_mode !== 'continue')
				)
					return;
				if (event.data.data?.typing) {
					if (!typingUsers.some((entry) => entry.id === sender.id))
						typingUsers = [...typingUsers, { id: sender.id, name: sender.name }];
					clearTimeout(typingUsersTimeout[sender.id]);
					typingUsersTimeout[sender.id] = setTimeout(() => removeTypingUser(sender.id), 5000);
				} else {
					removeTypingUser(sender.id);
				}
				return;
			}
			if (event.shared) {
				if (type === 'chat:messages') {
					removeTypingUser(event.user_id);
					mergeChatMessages(event.data.data);
					return;
				}
				if (type === 'chat:access' || type === 'chat:active') {
					if (type === 'chat:access') clearTyping();
					if (type === 'chat:access' || event.data.data?.active === false) await refreshChat();
					return;
				}
				if (!history.messages[event.message_id]) await refreshChat();
				if ($chatId !== event.chat_id) return;
			}
			if (type === 'chat:reload') {
				await loadChat();
				return;
			}
			if (type === 'chat:message:tasks') {
				chatTasks = event?.data?.data?.tasks ?? [];
				return;
			}
			if (type === 'chat:list') {
				return;
			}
			let message = history.messages[event.message_id];
			if (message) message = { ...message };

			if (message) {
				const data = event?.data?.data ?? null;

				queueMicrotask(() => bridge?.update());
				if (type === 'status') {
					const prev = Array.isArray(message?.statusHistory) ? message.statusHistory : [];
					if (data?.kind === 'running_clear') {
						message.statusHistory = prev.filter((s: any) => s?.kind !== 'running');
					} else if (data?.kind === 'running') {
						const next = prev.filter((s: any) => s?.kind !== 'running');
						next.push(data);
						message.statusHistory = next;
					} else {
						message.statusHistory = [...prev, data];
					}
				} else if (type === 'chat:active') {
					if (!data?.active) {
						taskIds = null;
						if (
							$chatId &&
							!$temporaryChatEnabled &&
							hasPendingAssistantLeaf(event?.message_id ?? null)
						) {
							await loadChat();
						}
						if ($chatId && !$temporaryChatEnabled) {
							updateLastReadAt($chatId);
						}
					}
				} else if (type === 'response:completion' || type === 'chat:completion') {
					if (type === 'response:completion') {
						responseCompletionEventHandler(data, message);
					} else {
						await chatCompletionEventHandler(data, message, event.chat_id, event.shared);
					}
					autoScrollToBottom();
					return;
				} else if (type === 'chat:tasks:cancel') {
					for (const interaction of [...activeBrowserInteractions]) {
						if (interaction.messageId === event.message_id) {
							resolveBrowserInteraction(interaction, getCancelledInteractionValue(interaction));
						}
					}
					message.bridgeCancelled = true;
					bridgeCancellations.get(event.message_id)?.();
					if (data?.output) {
						message.output = data.output;
					}
					if (!event.shared && event.message_id === history.currentId) {
						taskIds = null;
						// Set all response messages to done
						if (message.parentId && history.messages[message.parentId]) {
							for (const messageId of history.messages[message.parentId].childrenIds) {
								if (history.messages[messageId]) {
									history.messages[messageId].done = true;
								}
							}
						}
						message.done = true;
						await processNextInQueue($chatId);
					} else {
						message.done = true;
					}
				} else if (type === 'chat:message:delta' || type === 'message') {
					message.content += data.content;
				} else if (type === 'chat:message' || type === 'replace') {
					message.content = data.content;
				} else if (type === 'chat:message:voice') {
					message.meta = { ...message.meta, voice: data.voice };
				} else if (type === 'chat:message:files' || type === 'files') {
					message.files = isTemporaryChatId(event.chat_id)
						? [...(message.files ?? []), ...data.files]
						: data.files;
				} else if (type === 'chat:message:embeds' || type === 'embeds') {
					message.embeds = data.embeds;

					// Auto-scroll to the embed once it's rendered in the DOM
					await tick();
					setTimeout(() => {
						const embedEl = document.getElementById(`${event.message_id}-embeds-container`);
						if (embedEl) {
							embedEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
						}
					}, 100);
				} else if (type === 'chat:message:error') {
					const responseCompleted = message.done;
					if (event.shared) {
						message.error = data.error;
						message.done = true;
					} else handleOpenAIError(data.error, message);
					if (!event.shared && !responseCompleted) {
						if (event.message_id === history.currentId) {
							await processNextInQueue(event.chat_id);
						}
					}
				} else if (type === 'chat:message:follow_ups') {
					message.followUps = data.follow_ups;

					if (shouldAutoScrollResponse()) {
						scrollToBottom('smooth');
					}
				} else if (type === 'chat:outlet') {
					// Outlet filter ran on backend — sync in-memory state
					const outletMessages = data.messages ?? [];
					for (const msg of outletMessages) {
						if (msg?.id && history.messages[msg.id]) {
							const existing = history.messages[msg.id];
							if (existing.content !== msg.content) {
								history.messages[msg.id] = {
									...existing,
									...msg
								};
							}
						}
					}
					history = history;
					return; // Patches history.messages directly; skip the trailing write-back.
				} else if (type === 'chat:message:favorite') {
					// Update message favorite status
					message.favorite = data.favorite;
				} else if (type === 'chat:title') {
					chatTitle.set(data);
					if (embedded && $chatId) {
						await onEmbeddedChatTitle?.($chatId, data);
					}
					await refreshChatList(localStorage.token);
					return; // The message copy is stale after the await; skip the trailing write-back.
				} else if (type === 'chat:tags') {
					chat = await getChatById(localStorage.token, $chatId, { windowed: true });
					allTags.set(await getAllTags(localStorage.token));
					return;
				} else if (type === 'source' || type === 'citation') {
					if (data?.type === 'code_execution') {
						// Code execution; update existing code execution by ID, or add new one.
						if (!message?.code_executions) {
							message.code_executions = [];
						}

						const existingCodeExecutionIndex = message.code_executions.findIndex(
							(execution) => execution.id === data.id
						);

						if (existingCodeExecutionIndex !== -1) {
							message.code_executions[existingCodeExecutionIndex] = data;
						} else {
							message.code_executions.push(data);
						}

						message.code_executions = message.code_executions;
					} else {
						// Regular source.
						if (message?.sources) {
							message.sources.push(data);
						} else {
							message.sources = [data];
						}
					}
				} else if (type === 'notification') {
					const toastType = data?.type ?? 'info';
					const toastContent = data?.content ?? '';

					if (toastType === 'success') {
						toast.success(toastContent);
					} else if (toastType === 'error') {
						toast.error(toastContent);
					} else if (toastType === 'warning') {
						toast.warning(toastContent);
					} else {
						toast.info(toastContent);
					}
				// [ECHO-V6-HOOK] Éradication UCTP/eval(JS) : dispatch typé natif echo:print_message
				} else if (type === 'echo:print_message') {
					try {
						const selector = typeof data?.selector === 'string' ? data.selector : '';
						const result = await printIsolatedElement(
							selector,
							$i18n.t('echo.lib.ui.print_container_not_found')
						);
						if (cb) {
							cb(result);
						}
					} catch (error) {
						console.error('[ECHO] Print isolation error:', error);
						if (cb) {
							cb({
								success: false,
								error: error instanceof Error ? error.message : String(error)
							});
						}
					}
				} else if (type.startsWith('terminal:')) {
					terminalEventHandler(type, data, message);
				} else {
					console.log('Unknown message type', data);
				}

				if (message) history.messages[event.message_id] = message;
			}
		} else {
			// Non-active chat completion: queue stays in the global store.
			// navigateHandler will process it when the user returns to that chat.
		}
	};

	const onMessageHandler = async (event: {
		origin: string;
		source: unknown;
		data: { type: string; text?: string; toolId?: string; error?: string | null };
	}) => {
		const isSameOrigin = event.origin === window.origin;
		const type = event.data?.type;

		// Prompt-driving types are trusted only same-origin, from our own embed iframes
		// (opaque srcdoc origin, submission still confirmed below) or via explicit opt-in.
		const promptTypes = ['input:prompt', 'input:prompt:submit', 'action:submit'];
		const isOwnEmbed = isEmbedWindow(event.source);
		const isTrusted = isSameOrigin || isOwnEmbed;

		// Non-prompt message types are always restricted to same-origin only.
		if (!isSameOrigin && !promptTypes.includes(type)) {
			return;
		}

		// Prompt types from an untrusted cross-origin source are silently dropped.
		if (promptTypes.includes(type) && !isTrusted) {
			return;
		}

		if (type === 'action:submit') {
			console.debug(event.data.text);

			if (prompt !== '') {
				if (isSameOrigin) {
					await tick();
					submitHandler(prompt);
				} else {
					eventConfirmationInput = false;
					eventConfirmationTimeoutMs = null;
					eventConfirmationTitle = $i18n.t('Confirm Prompt from Embed');
					eventConfirmationMessage = prompt;
					eventInteractionId = null;
					eventCallback = async (confirmed: boolean) => {
						if (confirmed) {
							await tick();
							submitHandler(prompt);
						}
					};
					showEventConfirmation = true;
				}
			}
		}

		if (type === 'input:prompt') {
			console.debug(event.data.text);

			const inputElement = document.getElementById('chat-input');

			if (inputElement) {
				messageInput?.setTextHandler(event.data.text);
				messageInput?.focus({ preventScroll: true });
			}
		}

		if (type === 'input:prompt:submit') {
			console.debug(event.data.text);

			if (event.data.text !== '') {
				if (isSameOrigin) {
					await tick();
					submitHandler(event.data.text);
				} else {
					eventConfirmationInput = false;
					eventConfirmationTimeoutMs = null;
					eventConfirmationTitle = $i18n.t('Confirm Prompt from Embed');
					eventConfirmationMessage = event.data.text;
					eventInteractionId = null;
					eventCallback = async (confirmed: boolean) => {
						if (confirmed) {
							await tick();
							submitHandler(event.data.text);
						}
					};
					showEventConfirmation = true;
				}
			}
		}
	};

	const stopAudio = () => {
		try {
			speechSynthesis.cancel();
			$audioQueue?.stop();
		} catch {}
	};

	const hasPendingAssistantLeaf = (messageId: string | null = null) =>
		(messageId ? [history.messages[messageId]] : Object.values(history.messages)).some(
			(message: any) =>
				message?.role === 'assistant' && !message.done && (message.childrenIds?.length ?? 0) === 0
		);

	const handleSocketConnect = async () => {
		clearTyping();
		if (!$chatId || !$socket?.id) return;
		if (isTemporaryChatId($chatId)) {
			const id = $chatId;
			try {
				const result = await resumeTemporaryChat(localStorage.token, id, $socket.id);
				if ($chatId !== id) return;
				taskIds = result.task_ids.length ? result.task_ids : null;
				for (const stream of result.streams) {
					const message = history.messages[stream.message_id];
					if (message && !message.done) message.output = stream.output;
				}

				if (!taskIds) {
					for (const message of Object.values(history.messages) as any[]) {
						if (message.role === 'assistant' && !message.done) {
							message.done = true;
							message.error = { content: $i18n.t('Connection lost. Please retry.') };
						}
					}
				}
				history = history;
			} catch (error) {
				toast.error(getErrorMessage(error));
			}
			return;
		}
		joinedChatId = '';
		syncChatRoom($socket, $chatId, $temporaryChatEnabled);
		const id = $chatId;
		const tasks = await getTaskIdsByChatId(localStorage.token, id).catch(() => null);
		if ($chatId !== id || !tasks) return;
		taskIds = tasks.task_ids?.length ? tasks.task_ids : null;
		if (!taskIds && hasPendingAssistantLeaf()) {
			// A server restart can leave unfinished messages without a completion event.
			const loaded = await loadChat();
			if (loaded && $chatId === id) await processNextInQueue(id);
		}
	};

	onMount(() => {
		loading = true;
		console.log('mounted');
		window.addEventListener('message', onMessageHandler);
		$socket?.on('events', chatEventHandler);
		$socket?.on('connect', handleSocketConnect);
		$socket?.on('disconnect', clearTyping);
		$socket?.on('disconnect', clearPresence);
		$socket?.on('disconnect', clearLocalBrowserInteractions);
		const unsubscribeEchoChatTasks = subscribeEchoChatTasks((cid, nextTasks) => {
			if (cid && cid === $chatId) {
				chatTasks = nextTasks;
			}
		});

		$audioQueue?.destroy();

		const audioQueueInstance = new AudioQueue(
			document.getElementById('audioElement'),
			() => $settings.responseAutoPlayback ?? false
		);
		audioQueue.set(audioQueueInstance);

		// Restore direct terminal enabled states based on persisted selectedTerminalId
		if ($settings?.terminalServers?.length) {
			settings.set({
				...$settings,
				terminalServers: ($settings.terminalServers ?? []).map((s) => ({
					...s,
					enabled: $selectedTerminalId !== null && s.url === $selectedTerminalId
				}))
			});
		}

		if ($page.url.pathname === '/' || $page.url.pathname.startsWith('/folders/')) {
			tick().then(initNewChat);
		}

		const selectedFolderSubscribe = selectedFolder.subscribe(async (folder) => {
			await tick();
			// Folder defaults apply to new chats only.
			if (!history.currentId && folder) {
				applyFolderTerminal(folder);
				if (folder.data?.terminal_id) {
					await refreshAgentModels();
					if (history.currentId || $selectedFolder?.id !== folder.id) return;
				}
				const folderModels = normalizeSelectedModels(folder.data?.model_ids ?? []);
				if (!equal(selectedModels, folderModels)) {
					selectedModels = folderModels;
				}
			}
		});

		const echoCodexDetachUnsubscribe = echoCodexDetachedFile.subscribe((evt) => {
			if (!evt || !$chatId || evt.chatId !== $chatId) return;
			echoCodexDetachedFile.set(null);
			const detachedIds = new Set(evt.detachedFileIds ?? []);
			const shouldDrop = (item: any) => {
				const itemId = item?.id ?? item?.file?.id;
				if (detachedIds.size > 0 && itemId && detachedIds.has(itemId)) {
					return true;
				}
				if (detachedIds.size === 0 && evt.path) {
					const itemName = item?.name || item?.filename || item?.file?.filename || '';
					const itemPath = item?.path || '';
					if (
						(itemName && (itemName === evt.path || evt.path.endsWith(`_${itemName}`))) ||
						itemPath === evt.path
					) {
						return true;
					}
				}
				return false;
			};
			const nextChatFiles = chatFiles.filter((item: any) => !shouldDrop(item));
			if (chat?.chat && Array.isArray(chat.chat.files)) {
				const nextStored = chat.chat.files.filter((item: any) => !shouldDrop(item));
				if (nextStored.length !== chat.chat.files.length) {
					chat = {
						...chat,
						chat: {
							...chat.chat,
							files: nextStored
						}
					};
				}
			}
			if (nextChatFiles.length !== chatFiles.length) {
				chatFiles = nextChatFiles;
			}
		});

		const storageChatInput = sessionStorage.getItem(
			`chat-input${chatIdProp ? `-${chatIdProp}` : ''}`
		);

		const init = async () => {
			if (!chatIdProp) {
				loading = false;
				await tick();
			}

			if (storageChatInput) {
				prompt = '';
				messageInput?.setText('');

				files = [];
				selectedToolIds = [];
				selectedFilterIds = [];
				webSearchEnabled = false;
				imageGenerationEnabled = false;
				codeInterpreterEnabled = false;

				await restoreChatInput(storageChatInput);
			}

			messageInput?.focus({ preventScroll: true });
		};
		init();

		return () => {
			try {
				clearLocalBrowserInteractions();
				clearTimeout(saveControlsTimer);
				saveControls();
				if (chatIdProp && !$temporaryChatEnabled) {
					updateLastReadAt(chatIdProp);
				}
				selectedFolderSubscribe();
				echoCodexDetachUnsubscribe();

				// Clear the selected chat when leaving the chat surface (e.g. navigating
				// to the admin panel), otherwise the previously-viewed chat stays selected
				// in the sidebar and deleting/archiving it wrongly navigates away.
				clearTyping();
				clearPresence();
				if (joinedChatId && $socket?.connected)
					$socket.emit('events:chat', { chat_id: joinedChatId, data: { type: 'leave' } });
				joinedChatId = '';
				chatId.set('');
				chatTitle.set('');

				window.removeEventListener('message', onMessageHandler);
				$socket?.off('events', chatEventHandler);
				$socket?.off('connect', handleSocketConnect);
				$socket?.off('disconnect', clearTyping);
				$socket?.off('disconnect', clearPresence);
				$socket?.off('disconnect', clearLocalBrowserInteractions);
				unsubscribeEchoChatTasks();
				audioQueueInstance?.destroy();
				audioQueue.set(null);
			} catch (e) {
				console.error(e);
			}
		};
	});

	// File upload functions

	const uploadGoogleDriveFile = async (fileData) => {
		console.log('Starting uploadGoogleDriveFile with:', {
			id: fileData.id,
			name: fileData.name,
			url: fileData.url,
			headers: {
				Authorization: `Bearer ${token}`
			}
		});

		// Validate input
		if (!fileData?.id || !fileData?.name || !fileData?.url || !fileData?.headers?.Authorization) {
			throw new Error('Invalid file data provided');
		}

		const tempItemId = uuidv4();
		const fileItem = {
			type: 'file',
			file: '',
			id: null,
			url: fileData.url,
			name: fileData.name,
			collection_name: '',
			status: 'uploading',
			error: '',
			itemId: tempItemId,
			size: 0
		};

		try {
			files = [...files, fileItem];
			console.log('Processing web file with URL:', fileData.url);

			// Configure fetch options with proper headers
			const fetchOptions = {
				headers: {
					Authorization: fileData.headers.Authorization,
					Accept: '*/*'
				},
				method: 'GET'
			};

			// Attempt to fetch the file
			console.log('Fetching file content from Google Drive...');
			const fileResponse = await fetch(fileData.url, fetchOptions);

			if (!fileResponse.ok) {
				const errorText = await fileResponse.text();
				throw new Error(`Failed to fetch file (${fileResponse.status}): ${errorText}`);
			}

			// Get content type from response
			const contentType = fileResponse.headers.get('content-type') || 'application/octet-stream';
			console.log('Response received with content-type:', contentType);

			// Convert response to blob
			console.log('Converting response to blob...');
			const fileBlob = await fileResponse.blob();

			if (fileBlob.size === 0) {
				throw new Error('Retrieved file is empty');
			}

			console.log('Blob created:', {
				size: fileBlob.size,
				type: fileBlob.type || contentType
			});

			// Create File object with proper MIME type
			const file = new File([fileBlob], fileData.name, {
				type: fileBlob.type || contentType
			});

			console.log('File object created:', {
				name: file.name,
				size: file.size,
				type: file.type
			});

			if (file.size === 0) {
				throw new Error('Created file is empty');
			}

			// If the file is an audio file, provide the language for STT.
			let metadata = null;
			if (
				(file.type.startsWith('audio/') || file.type.startsWith('video/')) &&
				$settings?.audio?.stt?.language
			) {
				metadata = {
					language: $settings?.audio?.stt?.language
				};
			}

			// Upload file to server
			console.log('Uploading file to server...');
			const uploadedFile = await uploadFile(localStorage.token, file, metadata);

			if (!uploadedFile) {
				throw new Error('Server returned null response for file upload');
			}

			console.log('File uploaded successfully:', uploadedFile);

			// Update file item with upload results
			fileItem.status = 'uploaded';
			fileItem.file = uploadedFile;
			fileItem.id = uploadedFile.id;
			fileItem.size = file.size;
			fileItem.collection_name = uploadedFile?.meta?.collection_name;
			fileItem.url = `${uploadedFile.id}`;

			files = files;
			toast.success($i18n.t('File uploaded successfully'));
		} catch (e) {
			console.error('Error uploading file:', e);
			fileItem.status = 'error';
			fileItem.error = e.message || `${e}`;
			files = files.filter((f) => f.itemId !== tempItemId);
			toast.error(
				$i18n.t('Error uploading file: {{error}}', {
					error: e.message || 'Unknown error'
				})
			);
		}
	};

	// [ECHO-V6-HOOK] Scraping web côté echo-webui désactivé (couvert en isolation par echo-browser-worker)
	const uploadWeb = async (_urls?: unknown) => {
		return;
	};

	const onUpdate = async ({ file }: { file?: any } = {}) => {
		if (file?.itemId) {
			chatRequestQueues.update((q) => ({
				...q,
				[$chatId]: (q[$chatId] ?? []).map((message) =>
					(message.files ?? []).some((item) => item.itemId === file.itemId)
						? {
								...message,
								files: message.files.map((item) => (item.itemId === file.itemId ? file : item))
							}
						: message
				)
			}));
		}

		await processNextInQueue($chatId);
	};

	const onUpload = async (event) => {
		const { type, data } = event;

		if (type === 'google-drive') {
			await uploadGoogleDriveFile(data);
		} else if (type === 'web') {
			await uploadWeb(data);
		}
	};

	const onHistoryChange = (history) => {
		if (history) {
			bridge?.update();
		}
	};

	$: onHistoryChange(history);

	let callMode = 'current';
	let bridge: RealtimeCall;
	let releaseCallWakeLock = () => {};
	const updateCallWakeLock = (active: boolean) => {
		releaseCallWakeLock();
		releaseCallWakeLock = active ? acquireWakeLock() : () => {};
	};
	$: callInProgress =
		($showCallOverlay && callMode === 'current') || !!(bridge?.connected || bridge?.connecting);
	$: updateCallWakeLock(callInProgress);
	onDestroy(() => releaseCallWakeLock());

	const bridgeCancellations = new Map<string, () => void>();
	const visibleMessageText = (message: any) =>
		getOutputText(message?.output) || removeAllDetails(message?.content ?? '');

	const generateVoiceChatMetadata = async (
		_chatId: string,
		modelId: string,
		content: string,
		initialTitle: string
	) => {
		const token = localStorage.token;
		const messages = [{ role: 'user', content }];
		const autoTitle = $settings?.title?.auto ?? true;
		const autoTags = $settings?.autoTags ?? true;
		const title = autoTitle
			? await generateTitle(token, modelId, messages, _chatId).catch((error) => {
					console.error('Could not generate voice chat title', error);
					return null;
				})
			: null;
		const savedChat = await getChatById(token, _chatId, { windowed: true });
		if (savedChat.title === initialTitle) {
			const updated = await updateChatById(token, _chatId, {
				title: title || content.slice(0, 100)
			});
			if ($chatId === _chatId) {
				chatTitle.set(updated.title);
				if (embedded) await onEmbeddedChatTitle?.(_chatId, updated.title);
			}
			await refreshChatList(token);
		}
		if (autoTags) {
			const tags = await generateTags(token, modelId, messages, _chatId);
			for (const tag of tags) await addTagById(token, _chatId, tag);
			allTags.set(await getAllTags(token));
		}
	};

	const addVoiceMessage = async (
		role: string,
		content: string,
		voice: any,
		parentId: string | null = history.currentId
	) => {
		const branch = createMessagesList(history, history.currentId);
		let parentIndex = branch.findIndex((entry) => entry.id === parentId);
		// A chat answer can have been inserted while this spoken reply was being generated.
		// Keep the reply on that branch, before the next user turn, rather than losing it as a sibling.
		if (role === 'assistant' && parentIndex >= 0) {
			while (branch[parentIndex + 1]?.role === 'assistant') parentIndex++;
			parentId = branch[parentIndex].id;
		}
		const nextMessage = parentIndex >= 0 ? branch[parentIndex + 1] : null;
		const id = uuidv4();
		const message = {
			id,
			parentId,
			childrenIds: [] as string[],
			role,
			content,
			done: true,
			timestamp: Math.floor(Date.now() / 1000),
			meta: { voice },
			...(role === 'assistant' ? { model: voice.model, modelName: voice.model, modelIdx: 0 } : {})
		};
		const changedMessages: Record<string, any> = { [id]: message };
		history.messages[id] = message;
		if (parentId && history.messages[parentId]) {
			history.messages[parentId].childrenIds.push(id);
			// A second transcript can arrive before the first spoken reply finishes.
			// Insert that reply before the next user message without switching branches.
			if (role === 'assistant' && nextMessage?.role === 'user') {
				nextMessage.parentId = id;
				message.childrenIds.push(nextMessage.id);
				history.messages[parentId].childrenIds = history.messages[parentId].childrenIds.filter(
					(childId: string) => childId !== nextMessage.id
				);
				changedMessages[nextMessage.id] = nextMessage;
			}
		}
		if (history.currentId === parentId) history.currentId = id;
		history = history;
		if (!$chatId) {
			const modelId = selectedModelIds[0];
			const _chatId = await initChatHandler(history);
			if (_chatId && !$temporaryChatEnabled) {
				// Realtime replies need no chat completion; start metadata work at chat creation.
				void generateVoiceChatMetadata(_chatId, modelId, content, chat.title).catch((error) => {
					console.error('Could not save voice chat metadata', error);
				});
			}
		} else if (!$temporaryChatEnabled) {
			// Patch only the new message, so a running backend turn keeps its current output.
			await updateChatById(
				localStorage.token,
				$chatId,
				{
					history: { currentId: history.currentId, messages: changedMessages }
				},
				null,
				{ light: true }
			);
		}
		return id;
	};

	const saveVoice = async (id: string, voice: any) => {
		const message = history.messages[id];
		if (!message) return;
		const previous = message.meta?.voice ?? {};
		const speech = new Map((previous.speech ?? []).map((item: any) => [item.item_id, item]));
		for (const item of voice.speech ?? []) speech.set(item.item_id, item);
		const merged = { ...previous, ...voice, speech: [...speech.values()] };
		message.meta = { ...message.meta, voice: merged };
		history = history;
		if ($chatId && !$temporaryChatEnabled) {
			const response = await fetch(`${WEBUI_API_BASE_URL}/chats/${$chatId}/messages/${id}`, {
				method: 'POST',
				headers: {
					Authorization: `Bearer ${localStorage.token}`,
					'Content-Type': 'application/json'
				},
				body: JSON.stringify({ voice: merged })
			});
			if (!response.ok) throw new Error('Could not save voice metadata');
		}
	};

	onMount(() => {
		bridge = new RealtimeCall({
			context: () => {
				const model =
					selectedModelIds.length === 1
						? $models.find((model) => model.id === selectedModelIds[0])
						: null;
				return {
					chatId: isTemporaryChatId($chatId) ? undefined : $chatId || undefined,
					modelId: model && !('direct' in model && model.direct) ? model.id : '',
					terminalId: $selectedTerminalId || undefined,
					voiceModel: $config?.audio?.realtime?.model,
					voice: model?.info?.meta?.voice?.voice || $config?.audio?.realtime?.voice,
					messages: createMessagesList(history, history.currentId).map((message) => {
						const voice = message.meta?.voice;
						const spoken = voice && message.model === voice.model && !message.output?.length;
						const state = getBridgeTurnState(message);
						const speech = !spoken
							? (voice?.speech ?? [])
									.map((item: any) => item.transcript)
									.filter(Boolean)
									.join('\n')
							: '';
						let content = visibleMessageText(message);
						if (message.role === 'assistant') {
							const source = spoken
								? 'Historical voice transcript, not current task status'
								: 'Chat model';
							content = `[${source}; message_id=${message.id}; state=${state}]\n${state === 'completed' ? content : ''}`;
							if (speech)
								content += `\n[Historical voice transcript, not current task status]\n${speech}`;
						}
						return { role: message.role, content };
					})
				};
			},
			addMessage: addVoiceMessage,
			submit: submitHandler,
			message: (id) => history.messages[id],
			visibleText: visibleMessageText,
			saveVoice,
			stop: async (id) => {
				const message = history.messages[id];
				if (!message || message.bridgeCancelled) return;
				let timer: ReturnType<typeof setTimeout> | undefined;
				const settled = new Promise<void>((resolve, reject) => {
					bridgeCancellations.set(id, resolve);
					timer = setTimeout(
						() => reject(new Error('Backend cancellation was not confirmed')),
						15000
					);
				});
				try {
					await Promise.all([stopResponse(false, id), settled]);
				} finally {
					clearTimeout(timer);
					bridgeCancellations.delete(id);
				}
			},
			change: () => {
				bridge = bridge;
			},
			error: (message) => toast.error(message)
		});
		return () => bridge?.end();
	});
	// Only real navigation resets the chat; shallow sidebar state changes must preserve it.
	afterNavigate(async ({ from, to }) => {
		// A navigation that mounts this page starts its new chat in onMount.
		if (
			from?.route.id === to?.route.id &&
			(to?.url.pathname === '/' || to?.url.pathname.startsWith('/folders/'))
		) {
			await tick();
			initNewChat();
		}
		stopAudio();
	});
	beforeNavigate(({ from, to }) => {
		if (!loading && !$temporaryChatEnabled) void saveDraft(getChatInputDraft(), getDraftChatId(), false);
		if (!embedded && to && from?.url.pathname !== to.url.pathname) loading = true;
		bridge?.end();
		pendingUrlActions = null;
	});
	$: if (!$user && (bridge?.connected || bridge?.connecting)) bridge.end();
	$: if (selectedModelIds && $models && $config) bridge?.syncModel();

	const dispatchCallOverlayAudio = (message, final = false) => {
		if (message.error || !$showCallOverlay || callMode !== 'current') {
			return;
		}

		const ttsSplitOn = $config?.audio?.tts?.split_on ?? 'punctuation';
		const messageContentParts = getMessageContentParts(
			getOutputText(message?.output) || removeAllDetails(message?.content ?? ''),
			ttsSplitOn
		);

		const sentContentPartCount = message.ttsSentContentPartCount ?? 0;
		const nextContentParts = (final ? messageContentParts : messageContentParts.slice(0, -1)).slice(
			sentContentPartCount
		);
		const pendingContentPartIndex = nextContentParts.findIndex(
			(content) =>
				!final &&
				ttsSplitOn === 'punctuation' &&
				(content.split(/\s+/).length < 4 || content.length < 50)
		);
		const dispatchContentParts =
			pendingContentPartIndex === -1
				? nextContentParts
				: nextContentParts.slice(0, pendingContentPartIndex);

		dispatchContentParts.forEach((content) => {
			eventTarget.dispatchEvent(
				new CustomEvent('chat', {
					detail: {
						id: message.id,
						content
					}
				})
			);
		});
		message.ttsSentContentPartCount = sentContentPartCount + dispatchContentParts.length;
	};

	// Web functions

	const openCallOverlay = () => {
		if (isShared) return;

		if (!($user?.role === 'admin' || ($user?.permissions?.chat?.call ?? true))) {
			return;
		}

		if (
			$user?.role !== 'admin' &&
			!($user?.permissions?.chat?.stt ?? true) &&
			!$config?.audio?.realtime?.enabled
		) {
			return;
		}

		if (selectedModels.length > 1) {
			toast.error($i18n.t('Select only one model to call'));
			return;
		}

		if (
			!bridge?.connected &&
			!bridge?.connecting &&
			!$config?.audio?.realtime?.enabled &&
			$config?.audio?.stt?.engine === 'web'
		) {
			toast.error($i18n.t('Call feature is not supported when using Web STT engine'));
			return;
		}

		showCallOverlay.set(true);
		showTabs.set(true);
	};

	const initNewChat = async () => {
		if (!loading && !$temporaryChatEnabled) void saveDraft(getChatInputDraft(), getDraftChatId(), false);
		terminalTabs?.prepareChatSwitch();
		loading = true;
		if (
			!embedded &&
			($showTabs === 'comments' || $showTabs === 'echo-side-chat' || typeof $showTabs === 'object')
		)
			showTabs.set(false);
		const signal = startChatLoad();
		modelDefaults = null;
		clearTimeout(saveControlsTimer);
		await saveControls();
		if (signal.aborted) return;
		if ($chatId) terminalContext = null;
		clearLocalBrowserInteractions();
		bridge?.end();
		console.log('initNewChat');
		resetWebSearchConfirmation();

		// Mark the outgoing chat as read before resetting; in-place created chats
		// keep chatIdProp undefined, so navigateHandler never marks them read.
		if ($chatId && !$temporaryChatEnabled) {
			updateLastReadAt($chatId);
		}

		if ($user?.role !== 'admin' && $user?.permissions?.chat?.temporary_enforced) {
			await temporaryChatEnabled.set(true);
		}

		if ($settings?.temporaryChatByDefault ?? false) {
			if ($temporaryChatEnabled === false) {
				await temporaryChatEnabled.set(true);
			} else if ($temporaryChatEnabled === null) {
				// if set to null set to false; refer to temp chat toggle click handler
				await temporaryChatEnabled.set(false);
			}
		}

		if ($page.url.searchParams.get('temporary-chat') === 'true') {
			await temporaryChatEnabled.set(true);
		}

		if ($user?.role !== 'admin' && !$user?.permissions?.chat?.temporary) {
			await temporaryChatEnabled.set(false);
		}

		const availableModels = $models
			.filter((m) => !(m?.info?.meta?.hidden ?? false))
			.map((m) => m.id);

		const defaultModels = normalizeSelectedModels();

		let modelSearch = '';
		const openModelSelectorWithSearch = async (modelId: string) => {
			const modelSelectorButton = document.getElementById('model-selector-model-button');
			modelSelectorButton?.click();

			await tick();

			const modelSelectorInput = document.getElementById(
				'model-search-input'
			) as HTMLInputElement | null;
			if (modelSelectorInput) {
				modelSelectorInput.focus();
				modelSelectorInput.value = modelId;
				modelSelectorInput.dispatchEvent(new Event('input', { bubbles: true }));
			}
		};

		if ($page.url.searchParams.get('models') || $page.url.searchParams.get('model')) {
			const urlModels = (
				$page.url.searchParams.get('models') ||
				$page.url.searchParams.get('model') ||
				''
			)?.split(',');

			if (urlModels.length === 1) {
				if (!$models.find((m) => m.id === urlModels[0])) {
					// Model not found; open model selector and prefill
					modelSearch = urlModels[0];
				} else {
					// Model found; set it as selected
					selectedModels = urlModels;
				}
			} else {
				// Multiple models; set as selected
				selectedModels = urlModels;
			}

			// Unavailable models filtering
			selectedModels = selectedModels.filter(
				(modelId) => modelId.startsWith('agent:') || $models.map((m) => m.id).includes(modelId)
			);
		} else {
			if ($selectedFolder) {
				// Folder defaults are explicit; never inherit a previous chat's selection.
				applyFolderTerminal($selectedFolder);
				if ($selectedFolder.data?.terminal_id) {
					await refreshAgentModels();
				}
				selectedModels = normalizeSelectedModels($selectedFolder.data?.model_ids ?? []);
			} else {
				if (sessionStorage.selectedModels) {
					// Set from session storage (temporary selection)
					selectedModels = JSON.parse(sessionStorage.selectedModels);
					sessionStorage.removeItem('selectedModels');
				} else {
					if ($settings?.models) {
						// Set from user settings
						selectedModels = $settings?.models;
					} else if (defaultModels && defaultModels.length > 0) {
						// Set from default models
						selectedModels = defaultModels;
					}
				}
			}

			// Unavailable & hidden models filtering
			selectedModels = normalizeSelectedModels(selectedModels);
		}

		// Ensure at least one model is selected
		if (selectedModels.length === 0 || (selectedModels.length === 1 && selectedModels[0] === '')) {
			if (availableModels.length > 0) {
				if (defaultModels && defaultModels.length > 0) {
					selectedModels = defaultModels.filter((modelId) => availableModels.includes(modelId));
				}

				if (
					selectedModels.length === 0 ||
					(selectedModels.length === 1 && selectedModels[0] === '')
				) {
					// Only fall back to first available model if default models didn't resolve
					selectedModels = [availableModels?.at(0) ?? ''];
				}
			} else {
				selectedModels = [''];
			}
		}

		if (!($user?.role === 'admin' || ($user?.permissions?.chat?.multiple_models ?? true))) {
			selectedModels = selectedModels.length > 0 ? [selectedModels[0]] : [''];
		}

		if ($mobile) {
			await showTabs.set(false);
		}
		await showCallOverlay.set(false);

		if (!embedded && $page.url.pathname.includes('/c/')) {
			window.history.replaceState(window.history.state, '', `/`);
		}

		autoScroll = true;

		// resetInput() must stay last: the selected model's defaults override the draft's selection.
		prompt = '';
		files = [];
		const chatInputPrompt = (await restoreChatInput(sessionStorage.getItem('chat-input')))
			? prompt
			: null;
		const previousChatId = $chatId;
		const previousMessageId = history.currentId;
		await resetInput();
		if (signal.aborted) return;
		// A chat opened or a message sent in the meantime keeps its id and history
		if (($chatId && $chatId !== previousChatId) || history.currentId !== previousMessageId) {
			loading = false;
			return;
		}
		await chatId.set('');
		await chatTitle.set('');

		treeIndex = null;
		windowMeta = null;
		inFlightMessageDetails.clear();

		history = {
			messages: {},
			currentId: null
		};

		// Apply folder defaults after restoring the draft and model defaults.
		applyFolderTerminal($selectedFolder);

		chatFiles = [];
		params = {};
		chatVariables = {};
		taskIds = null;
		chatTasks = [];

		const youtube = $page.url.searchParams.get('youtube');
		const loadUrl = $page.url.searchParams.get('load-url');
		const urls = [
			...(youtube ? [`https://www.youtube.com/watch?v=${youtube}`] : []),
			...(loadUrl ? [loadUrl] : [])
		];
		const call =
			$page.url.searchParams.get('call') === 'true' ||
			$page.url.searchParams.get('voice') === 'true';
		pendingUrlActions = urls.length || call ? { urls, call } : null;

		if ($page.url.searchParams.get('web-search') === 'true') {
			webSearchEnabled = true;
		}

		if ($page.url.searchParams.get('image-generation') === 'true') {
			imageGenerationEnabled = true;
		}

		if ($page.url.searchParams.get('code-interpreter') === 'true') {
			codeInterpreterEnabled = true;
		}

		if ($page.url.searchParams.get('tools')) {
			selectedToolIds = $page.url.searchParams
				.get('tools')
				?.split(',')
				.map((id) => id.trim())
				.filter((id) => id && ($tools ?? []).find((t) => t.id === id));
		} else if ($page.url.searchParams.get('tool-ids')) {
			selectedToolIds = $page.url.searchParams
				.get('tool-ids')
				?.split(',')
				.map((id) => id.trim())
				.filter((id) => id && ($tools ?? []).find((t) => t.id === id));
		}

		// Restore tool selection after OAuth redirect
		const pendingToolId = sessionStorage.getItem('pendingOAuthToolId');
		if (pendingToolId) {
			sessionStorage.removeItem('pendingOAuthToolId');
			if (!selectedToolIds.includes(pendingToolId)) {
				selectedToolIds = [...selectedToolIds, pendingToolId];
			}
		}

		loading = false;
		await tick();
		// Mounting the editor clears prompt, so apply the saved text afterward.
		messageInput?.setText(chatInputPrompt ?? '');
		if (modelSearch) await openModelSelectorWithSearch(modelSearch);

		// Consume call requests or the acknowledged Tether handoff.
		if ($desktopEvent && (!$desktopEvent.handoff || !embedded)) {
			const event = $desktopEvent;
			desktopEvent.set(null);

			if (event.handoff && !event.handoff.isCurrent()) {
				event.handoff.complete('The signed-in account changed. Try again from Tether.');
			} else if (event.type === 'call' || event.type === 'voice') {
				openCallOverlay();
				event.handoff?.complete(
					$showCallOverlay
						? undefined
						: 'Voice mode is unavailable. Check your model, permissions and voice settings in WebUI.'
				);
			} else if (event.type === 'query') {
				if (!messageInput) {
					event.handoff.complete('The WebUI composer is not ready. Send again from Spotlight.');
				} else {
					// Replace the restored new-chat draft; do not mix in its old attachments.
					files = event.data.files.map((file) => ({
						type: 'image',
						url: file.dataUrl,
						name: file.name
					}));
					messageInput.setText(event.data.query ?? '');
					await tick();
					if (event.handoff.isCurrent()) {
						event.handoff.complete();
						void submitHandler(event.data.query ?? '');
					} else {
						event.handoff.complete('The handoff expired. Send again from Spotlight.');
					}
				}
			}
		} else if ($page.url.searchParams.get('q')) {
			const q = $page.url.searchParams.get('q') ?? '';

			messageInput?.setTextHandler(q);
		}

		selectedModels = selectedModels.map((modelId) =>
			modelId.startsWith('agent:') || $models.map((m) => m.id).includes(modelId) ? modelId : ''
		);

		await tick();
		messageInput?.focus({ preventScroll: true });
	};

	const loadChat = async (signal = startChatLoad()) => {
		if (chatIdProp && chatIdProp !== $chatId) terminalTabs?.prepareChatSwitch();
		if (chatIdProp && chatIdProp !== $chatId) {
			terminalContext = null;
			treeIndex = null;
			windowMeta = null;
			inFlightMessageDetails.clear();
			history = { messages: {}, currentId: null };
		}
		const initialHistory = { ...history, messages: { ...history.messages } };
		noteChatDebug('loadChat start');
		// chatIdProp is empty for chats started from the home page (URL set via replaceState)
		chatId.set(chatIdProp || $chatId);
		noteChatDebug('loadChat set active chat id');

		if ($temporaryChatEnabled) {
			noteChatDebug('loadChat disabling temporary chat');
			temporaryChatEnabled.set(false);
		}

		const id = $chatId;
		const [loadedChat, loadedTags, pendingTaskIds] = await Promise.all([
			getChatById(localStorage.token, id, { signal, windowed: true }).catch(async (error) => {
				console.error('[note-chat] getChatById failed', {
					chatIdProp,
					activeChatId: $chatId,
					error
				});
				return null;
			}),
			getTagsById(localStorage.token, id, signal).catch(async (error) => {
				console.warn('[note-chat] getTagsById failed; continuing without tags', {
					chatIdProp,
					activeChatId: $chatId,
					error
				});
				return [];
			}),
			getTaskIdsByChatId(localStorage.token, id, signal)
				.then((res) => res?.task_ids ?? [])
				.catch((error) => {
					console.warn('[note-chat] getTaskIdsByChatId failed; continuing without tasks', {
						chatIdProp,
						activeChatId: $chatId,
						error
					});
					return [];
				})
		]);
		if (signal.aborted) return;
		noteChatDebug('getChatById completed', {
			found: !!loadedChat,
			chatId: loadedChat?.id,
			hasChatPayload: !!loadedChat?.chat,
			title: loadedChat?.title
		});

		try {
			if (loadedChat) {
				chat = loadedChat;
				tags = loadedTags;
				noteChatDebug('getTagsById completed', { tagCount: tags?.length ?? 0 });

				const chatContent = chat.chat;
				chatVariables = chat?.variables ?? {};

				if (chatContent) {
					noteChatDebug('chat payload found', {
						models: chatContent?.models,
						hasHistory: !!chatContent?.history,
						messageCount: Object.keys(chatContent?.history?.messages ?? {}).length
					});

					selectedModels =
						(chatContent?.models ?? undefined) !== undefined
							? chatContent.models
							: [chatContent.models ?? ''];
					if (selectedModels[0]?.startsWith('agent:')) {
						const terminalId = decodeURIComponent(selectedModels[0].split(':')[1]);
						if (isTerminalAvailable(terminalId)) {
							selectedTerminalId.set(terminalId);
							await refreshAgentModels();
						} else if ($terminalServers !== null) {
							selectedModels = selectedModels.filter((modelId) => !modelId.startsWith('agent:'));
						}
					}

					// An empty model list is not evidence that the chat's models are gone.
					if ($models.length > 0) {
						selectedModels = selectedModels.filter(
							(modelId) => modelId.startsWith('agent:') || $models.map((m) => m.id).includes(modelId)
						);
					}

					if (!($user?.role === 'admin' || ($user?.permissions?.chat?.multiple_models ?? true))) {
						selectedModels = selectedModels.length > 0 ? [selectedModels[0]] : [''];
					}
					if (
						selectedModels.length === 0 ||
						(selectedModels.length === 1 && selectedModels[0] === '')
					) {
						selectedModels = normalizeSelectedModels(selectedModels);
						noteChatDebug('normalized empty selected models after load', { selectedModels });
					}

					chatContent.history ??= convertMessagesToHistory(chatContent.messages);
					// Keep live updates received while the chat and tags were loading.
					for (const [id, message] of Object.entries(history.messages)) {
						if (initialHistory.messages[id] !== message)
							chatContent.history.messages[id] = { ...chatContent.history.messages[id], ...message };
					}
					if (history.currentId !== initialHistory.currentId)
						chat.current_message_id = history.currentId;
					history = chatContent.history;
					if (chat?.current_message_id && history?.messages?.[chat.current_message_id]) {
						history.currentId = chat.current_message_id;
					}

					treeIndex = loadedChat.tree_index ?? null;
					windowMeta = loadedChat.window_meta ?? null;
					if (Array.isArray(windowMeta?.checkpoints)) {
						echoChatCheckpoints.update((all) => ({
							...all,
							[id]: windowMeta!.checkpoints
						}));
					}

					// Sanitize history: repair orphaned references and structurally-malformed
					// nodes from failed regenerations (#24424, #24157, #20474)
					sanitizeHistory(history, treeIndex);

					chatTitle.set(chatContent.title);

					params = structuredClone(chatContent?.params ?? {});
					delete params.note_id;
					chatFiles = structuredClone(chatContent?.files ?? []);

					// Load tasks from chat-level DB field
					chatTasks = chat?.tasks ?? [];

					autoScroll = true;

					// Mark all non-current assistant messages as done
					if (history.currentId) {
						for (const message of Object.values(history.messages)) {
							if (
								message &&
								message.role === 'assistant' &&
								message.id !== history.currentId &&
								message.done !== false
							) {
								message.done = true;
							}
						}
					}

					// Reconcile active tasks with message state:
					// If the response is already done, remaining tasks are just background
					// work (follow-ups, title gen) that shouldn't block the input.
					const activeTaskIds = taskIds;
					const currentMessage = history.currentId ? history.messages[history.currentId] : null;
					noteChatDebug('task reconciliation completed', {
						pendingTaskCount: pendingTaskIds.length,
						hasCurrentMessage: !!currentMessage
					});
					const responseComplete = currentMessage?.role === 'assistant' && currentMessage?.done;

					if (taskIds === activeTaskIds) {
						if (pendingTaskIds.length > 0 && !responseComplete) {
							taskIds = pendingTaskIds;
						} else {
							taskIds = null;
							// No active tasks and message incomplete → generation was interrupted
							if (pendingTaskIds.length === 0) {
								for (const message of Object.values(history.messages)) {
									if (
										message?.role === 'assistant' &&
										(message.user_id ?? chat?.user_id) === $user?.id &&
										!message.done &&
										!messageHasPendingAskUser(message) &&
										!message.output?.some(
											(item) => item?.type === 'function_call' && item?.status === 'pending'
										)
									) {
										message.done = true;
										history = history;
									}
								}
							}
						}
					}

					if (signal.aborted) return;
					if (loading) {
						if (chatIdProp && !$temporaryChatEnabled) updateLastReadAt(chatIdProp);

						const restored = await restoreChatInput(
							sessionStorage.getItem(`chat-input${chatIdProp ? `-${chatIdProp}` : ''}`)
						);
						const chatInputPrompt = restored ? prompt : null;
						if (signal.aborted) return;
						await setDefaults(restored);
						if (signal.aborted) return;

						const lastMessage = history.currentId ? history.messages[history.currentId] : null;
						if (!lastMessage || lastMessage.role !== 'assistant' || lastMessage.done) {
							await processNextInQueue(chatIdProp);
						}
						if (signal.aborted) return;
						loading = false;
						await tick();
						if (signal.aborted) return;
						// Mounting the editor clears prompt, so apply the saved text afterward.
						if (chatInputPrompt !== null) messageInput?.setText(chatInputPrompt);
						messageInput?.focus({ preventScroll: true });
					}
					return true;
				} else {
					console.warn('[note-chat] chat response missing chat payload', {
						chatIdProp,
						activeChatId: $chatId,
						chat
					});
				}
			}
			console.warn('[note-chat] no chat returned from getChatById', {
				chatIdProp,
				activeChatId: $chatId
			});
			chat = null;
			if (!embedded) await goto('/');
			else loading = false;
			return false;
		} catch (error) {
			console.error('[Chat] Unexpected error in loadChat', {
				chatIdProp,
				activeChatId: $chatId,
				error
			});
			if ($chatId === chatIdProp && !signal?.aborted) {
				toast.error(`${error}`);
			}
			return false;
		} finally {
			if (($chatId === chatIdProp || $chatId === id) && !signal?.aborted) {
				loading = false;
			}
		}
	};

	const mergeWindowMessages = (incomingMessages: Record<string, any> = {}) => {
		for (const [mid, msg] of Object.entries(incomingMessages)) {
			const existing = history.messages[mid];
			if (existing && !existing._echoLazyDetails) {
				continue;
			}
			history.messages[mid] = msg;
		}
	};

	const applyWindowSliceMetadata = (id: string, slice: any) => {
		if (slice.tree_index) {
			treeIndex = slice.tree_index;
		}
		windowMeta = {
			...(windowMeta ?? {}),
			windowed: true,
			has_older: Boolean(slice.has_older),
			oldest_loaded_id: slice.oldest_loaded_id ?? windowMeta?.oldest_loaded_id ?? null,
			checkpoints: slice.checkpoints ?? windowMeta?.checkpoints ?? []
		};
		if (Array.isArray(slice.checkpoints)) {
			echoChatCheckpoints.update((all) => ({
				...all,
				[id]: slice.checkpoints
			}));
		}
		sanitizeHistory(history, treeIndex);
		history = history;
	};

	const loadOlderWindow = async (opts?: { beforeId?: string; toCheckpointId?: string }) => {
		const id = $chatId;
		if (!id || $temporaryChatEnabled) return;
		const slice = await getEchoChatWindow(
			id,
			{
				beforeId: opts?.beforeId ?? windowMeta?.oldest_loaded_id ?? undefined,
				toCheckpointId: opts?.toCheckpointId
			},
			localStorage.token
		).catch((err) => {
			console.error('[Chat] loadOlderWindow failed', err);
			toast.error(`${err}`);
			return null;
		});
		if ($chatId !== id || !slice) return;
		mergeWindowMessages(slice.messages ?? {});
		applyWindowSliceMetadata(id, slice);
	};

	const ensureBranchLoaded = async (targetId: string) => {
		const id = $chatId;
		if (!id || !targetId || $temporaryChatEnabled || history.messages[targetId]) return;
		const slice = await getEchoChatWindow(id, { targetId }, localStorage.token).catch((err) => {
			console.error('[Chat] ensureBranchLoaded failed', err);
			toast.error(`${err}`);
			return null;
		});
		if ($chatId !== id || !slice) return;
		mergeWindowMessages(slice.messages ?? {});
		applyWindowSliceMetadata(id, slice);
	};

	const ensureMessageDetails = async (messageId: string) => {
		const id = $chatId;
		if (!id || !messageId || $temporaryChatEnabled) return;
		const existing = history.messages?.[messageId];
		if (!existing?._echoLazyDetails || inFlightMessageDetails.has(messageId)) return;
		inFlightMessageDetails.add(messageId);
		try {
			const res = await fetchEchoMessageDetails(id, [messageId], localStorage.token).catch(
				(err) => {
					console.error('[Chat] ensureMessageDetails failed', err);
					return null;
				}
			);
			if ($chatId !== id || !res) return;
			const fullMsg = res?.messages?.[messageId];
			if (fullMsg) {
				const mergedMsg = {
					...existing,
					...fullMsg
				};
				delete mergedMsg._echoLazyDetails;
				history.messages[messageId] = mergedMsg;
				history = history;
			}
		} finally {
			inFlightMessageDetails.delete(messageId);
		}
	};

	const scrollToBottom = async (behavior = 'auto') => {
		await tick();
		if (messagesContainerElement) {
			messagesContainerElement.scrollTo({
				top: messagesContainerElement.scrollHeight,
				behavior
			});
			lastScrollTop = messagesContainerElement.scrollTop;

			// Re-scroll over two frames as content-visibility resolves estimated message heights.
			requestAnimationFrame(() => {
				if (messagesContainerElement && autoScroll) {
					messagesContainerElement.scrollTo({
						top: messagesContainerElement.scrollHeight,
						behavior
					});
					lastScrollTop = messagesContainerElement.scrollTop;
					requestAnimationFrame(() => {
						if (messagesContainerElement && autoScroll) {
							messagesContainerElement.scrollTo({
								top: messagesContainerElement.scrollHeight,
								behavior
							});
							lastScrollTop = messagesContainerElement.scrollTop;
						}
					});
				}
			});
		}
	};

	$: if (
		!loading &&
		(!fullWidthTabs || mainChatActive) &&
		autoScroll &&
		!$page.url.searchParams.has('message')
	) {
		scrollToBottom();
	}

	const scrollToTop = async () => {
		await messagesRef?.scrollToTop();
	};

	const shouldAutoScrollResponse = () =>
		autoScroll && ($settings?.scrollOnResponseGeneration ?? true);

	let scrollRAF = null;
	const autoScrollToBottom = () => {
		if (!shouldAutoScrollResponse()) return;

		if (!scrollRAF) {
			scrollRAF = requestAnimationFrame(async () => {
				scrollRAF = null;
				if (shouldAutoScrollResponse()) await scrollToBottom();
			});
		}
	};

	let processingQueueChats = new Set<string>();

	const processNextInQueue = async (targetChatId: string) => {
		if (processingQueueChats.has(targetChatId) || targetChatId !== $chatId) return;

		const queue = $chatRequestQueues[targetChatId];
		if (!queue || queue.length === 0 || queue[0].error) return;
		const lastMessage = history.currentId ? history.messages[history.currentId] : null;
		if (
			(lastMessage && lastMessage.role === 'assistant' && !lastMessage.done) ||
			queue.some((m) =>
				(m.files ?? []).some((file) => ['uploading', 'error'].includes(file.status))
			)
		) {
			return;
		}

		processingQueueChats.add(targetChatId);
		const boundary = queue.findIndex((entry) =>
			entry.files.some((file: any) => file.type === 'filesystem')
		);
		const queuedMessages =
			embedded || boundary === 0
				? queue.slice(0, 1)
				: boundary < 0
					? [...queue]
					: queue.slice(0, boundary);
		const queuedMessageIds = new Set(queuedMessages.map((m) => m.id));
		try {
			const combinedPrompt = queuedMessages.map((m) => m.prompt).join('\n\n');
			const combinedFiles = queuedMessages.flatMap((m) => m.files);

			chatRequestQueues.update((q) => ({
				...q,
				[targetChatId]: (q[targetChatId] ?? []).filter((m) => !queuedMessageIds.has(m.id))
			}));

			await submitPrompt(combinedPrompt, combinedFiles);
		} catch (error) {
			console.error(error);
			chatRequestQueues.update((q) => ({
				...q,
				[targetChatId]: [
					...queuedMessages.map((entry) => ({ ...entry, error: String(error) })),
					...(q[targetChatId] ?? [])
				]
			}));
		} finally {
			processingQueueChats.delete(targetChatId);
		}
	};

	const sendQueuedMessageNow = async (id) => {
		if (processingQueueChats.has($chatId)) return;

		const queue = $chatRequestQueues[$chatId] ?? [];
		const item = queue.find((m) => m.id === id);
		if (!item || (item.files ?? []).some((file) => ['uploading', 'error'].includes(file.status))) {
			return;
		}

		const targetChatId = $chatId;
		processingQueueChats.add(targetChatId);
		try {
			chatRequestQueues.update((q) => ({
				...q,
				[targetChatId]: queue.filter((m) => m.id !== id)
			}));
			await stopResponse(false);
			await tick();
			await submitPrompt(item.prompt, item.files);
		} catch (error) {
			toast.error(String(error));
			chatRequestQueues.update((q) => ({
				...q,
				[targetChatId]: [{ ...item, error: String(error) }, ...(q[targetChatId] ?? [])]
			}));
		} finally {
			processingQueueChats.delete(targetChatId);
			// Completion can arrive before submitPrompt returns, while the queue is locked.
			if ($chatId === targetChatId) {
				await processNextInQueue(targetChatId);
			}
		}
	};

	const editQueuedMessage = async (id) => {
		const queue = $chatRequestQueues[$chatId] ?? [];
		const item = queue.find((m) => m.id === id);
		if (!item) return;

		chatRequestQueues.update((q) => ({
			...q,
			[$chatId]: queue.filter((m) => m.id !== id)
		}));
		files = item.files;
		messageInput?.setText(item.prompt);

		await processNextInQueue($chatId);
	};

	const deleteQueuedMessage = async (id) => {
		const queue = $chatRequestQueues[$chatId] ?? [];
		chatRequestQueues.update((q) => ({
			...q,
			[$chatId]: queue.filter((m) => m.id !== id)
		}));

		await processNextInQueue($chatId);
	};

	const chatCompletedHandler = async (_chatId, modelId, responseMessageId, messages) => {
		// Backend handles outlet filters and persistence inline.
		// Just refresh the sidebar chat list.
		if ($chatId == _chatId && !$temporaryChatEnabled) {
			await refreshChatList(localStorage.token);
		}
	};

	const chatActionHandler = async (_chatId, actionId, modelId, responseMessageId, event = null) => {
		const messages = createMessagesList(history, responseMessageId);
		// Actions can also update this message through events.
		const original = structuredClone(history.messages[responseMessageId]);

		const res = await chatAction(localStorage.token, actionId, {
			model: modelId,
			messages: messages.map((m) => ({
				id: m.id,
				role: m.role,
				content: getOutputText(m.output) || m.content,
				info: m.info ? m.info : undefined,
				timestamp: m.timestamp,
				...(m.sources ? { sources: m.sources } : {})
			})),
			...(event ? { event: event } : {}),
			model_item: $models.find((m) => m.id === modelId),
			chat_id: _chatId,
			session_id: $socket?.id,
			id: responseMessageId
		}).catch((error) => {
			toast.error(`${error}`);
			if ($chatId === _chatId && history.messages[responseMessageId]) {
				history.messages[responseMessageId].error = { content: error };
			}
			return null;
		});

		if ($chatId !== _chatId) return;

		let changed = !equal(original, history.messages[responseMessageId]);
		if (res?.messages) {
			// Update chat history with the new messages
			for (const message of res.messages) {
				const updated = {
					...history.messages[message.id],
					...(typeof message.content === 'string' && history.messages[message.id].output?.length
						? { output: setOutputText(history.messages[message.id].output, message.content) }
						: {}),
					...message
				};
				if (!equal(history.messages[message.id], updated)) {
					history.messages[message.id] = updated;
					changed = true;
				}
			}
		}

		if (changed && !$temporaryChatEnabled) {
			await updateChatById(
				localStorage.token,
				_chatId,
				{
					models: selectedModels,
					history: history,
					files: chatFiles
				},
				null,
				{ light: true }
			);

			await refreshChatList(localStorage.token);
		}
	};

	const getChatEventEmitter = async (modelId: string, chatId: string = '') => {
		return setInterval(() => {
			$socket?.emit('usage', {
				action: 'chat',
				model: modelId,
				chat_id: chatId
			});
		}, 1000);
	};

	const createMessagePair = async (userPrompt) => {
		if (isShared) return;
		messageInput?.setText('');
		if (selectedModels.length === 0) {
			toast.error($i18n.t('Model not selected'));
		} else {
			const userMessageId = uuidv4();

			const responseMessages = [];
			for (const [modelIdx, modelId] of selectedModels.entries()) {
				const model = $models.filter((m) => m.id === modelId).at(0);

				if (model) {
					const responseMessageId = uuidv4();
					responseMessages.push({
						id: responseMessageId,
						parentId: userMessageId,
						childrenIds: [],
						role: 'assistant',
						user_id: $user?.id,
						content: `[RESPONSE] ${responseMessageId}`,
						done: true,

						model: modelId,
						modelName: model.name ?? model.id,
						modelIdx: modelIdx,
						timestamp: Math.floor(Date.now() / 1000)
					});
				}
			}

			if (responseMessages.length === 0) {
				toast.error($i18n.t('Model not found'));
				return;
			}

			const messages = createMessagesList(history, history.currentId);
			const parentMessage = messages.length !== 0 ? messages.at(-1) : null;

			const userMessage = {
				id: userMessageId,
				parentId: parentMessage ? parentMessage.id : null,
				childrenIds: responseMessages.map((m) => m.id),
				role: 'user',
				user_id: $user?.id,
				user: { id: $user?.id, name: $user?.name },
				content: userPrompt ? userPrompt : `[PROMPT] ${userMessageId}`,
				timestamp: Math.floor(Date.now() / 1000),
				models: selectedModels
			};

			if (parentMessage) {
				parentMessage.childrenIds.push(userMessageId);
				history.messages[parentMessage.id] = parentMessage;
			}
			history.messages[userMessageId] = userMessage;
			for (const responseMessage of responseMessages) {
				history.messages[responseMessage.id] = responseMessage;
			}

			history.currentId = responseMessages.at(-1).id;

			await tick();

			if (autoScroll) {
				scrollToBottom();
			}

			const _chatId = $chatId || (await getChatId(history));
			if (_chatId === null) return;
			if (!_chatId) {
				await initChatHandler(history);
			} else if (!$temporaryChatEnabled && !isTemporaryChatId(_chatId)) {
				const pair = [userMessage, ...responseMessages];
				await addChatMessagesById(
					localStorage.token,
					_chatId,
					Object.fromEntries(pair.map((message) => [message.id, message]))
				).catch((error) => toast.error(`${error}`));
			}
		}
	};

	const addMessages = async ({ modelId, parentId, messages }) => {
		const model = $models.filter((m) => m.id === modelId).at(0);

		let parentMessage = history.messages[parentId];
		let currentParentId = parentMessage ? parentMessage.id : null;
		for (const message of messages) {
			let messageId = uuidv4();

			if (message.role === 'user') {
				const userMessage = {
					id: messageId,
					parentId: currentParentId,
					childrenIds: [],
					timestamp: Math.floor(Date.now() / 1000),
					...message
				};

				if (parentMessage) {
					parentMessage.childrenIds.push(messageId);
					history.messages[parentMessage.id] = parentMessage;
				}

				history.messages[messageId] = userMessage;
				parentMessage = userMessage;
				currentParentId = messageId;
			} else {
				const responseMessage = {
					id: messageId,
					parentId: currentParentId,
					childrenIds: [],
					done: true,
					model: model.id,
					modelName: model.name ?? model.id,
					modelIdx: 0,
					timestamp: Math.floor(Date.now() / 1000),
					...message
				};

				if (parentMessage) {
					parentMessage.childrenIds.push(messageId);
					history.messages[parentMessage.id] = parentMessage;
				}

				history.messages[messageId] = responseMessage;
				parentMessage = responseMessage;
				currentParentId = messageId;
			}
		}

		history.currentId = currentParentId;
		await tick();

		if (autoScroll) {
			scrollToBottom();
		}

		if (!$chatId) {
			await initChatHandler(history);
		} else {
			await saveChatHandler($chatId, history);
		}
	};

	const responseCompletionEventHandler = (data, message) => {
		message.output = applyResponseStreamEvent(message.output ?? [], data);

		if (data?.type === 'response.output_text.delta') {
			const value = data.delta ?? '';
			if (!(message.content == '' && value == '\n')) {
				message.content += value;

				if (navigator.vibrate && ($settings?.hapticFeedback ?? false)) {
					navigator.vibrate(5);
				}
				dispatchCallOverlayAudio(message);
			}
		} else if (data?.type === 'response.completed' || data?.type?.endsWith('.done')) {
			message.content = getOutputText(message.output) || message.content;
		}

		history.messages[message.id] = message;
		history = history;
	};

	const chatCompletionEventHandler = async (data, message, chatId, shared = false) => {
		const { id, done, choices, content, output, sources, selected_model_id, error, usage } = data;

		if (error) {
			if (shared) message.error = error;
			else handleOpenAIError(error, message);
		}

		// Store raw OR-aligned output items from backend
		if (output) {
			message.output = output;
			message.content = getOutputText(output);
			if (
				data.type === 'response.output_text.delta' &&
				!shared &&
				navigator.vibrate &&
				$settings?.hapticFeedback
			) {
				navigator.vibrate(5);
			}
			if (!shared) dispatchCallOverlayAudio(message);
		}

		if (sources && !message?.sources) {
			message.sources = sources;
		}

		if (choices && !output) {
			if (choices[0]?.message?.content) {
				// Non-stream response
				message.content += choices[0]?.message?.content;
				if (!shared) dispatchCallOverlayAudio(message);
			} else {
				// Stream response
				let value = choices[0]?.delta?.content ?? '';
				if (message.content == '' && value == '\n') {
					console.log('Empty response');
				} else {
					message.content += value;

					if (!shared && navigator.vibrate && ($settings?.hapticFeedback ?? false)) {
						navigator.vibrate(5);
					}
					if (!shared) dispatchCallOverlayAudio(message);
				}
			}
		}

		if (content && !output) {
			// REALTIME_CHAT_SAVE is disabled
			message.content = content;

			if (!shared && navigator.vibrate && ($settings?.hapticFeedback ?? false)) {
				navigator.vibrate(5);
			}
			if (!shared) dispatchCallOverlayAudio(message);
		}

		if (selected_model_id) {
			message.selectedModelId = selected_model_id;
			message.arena = true;
		}

		if (usage) {
			message.usage = usage;
		}

		history.messages[message.id] = message;
		history = history;

		if (done) {
			message.done = true;
			message.meta = { ...message.meta, response_ended_at: Date.now() / 1000 };
			if (shared) return;
			if (message.error) {
				bridge?.update();
				await processNextInQueue(chatId);
				return;
			}
			const visibleContent =
				getOutputText(message?.output) || removeAllDetails(message?.content ?? '');

			if ($settings.responseAutoCopy) {
				copyToClipboard(visibleContent);
			}

			if ($settings.responseAutoPlayback && !$showCallOverlay && !bridge?.connected) {
				await tick();
				document.getElementById(`speak-button-${message.id}`)?.click();
			}

			// Emit chat event for TTS (only when call overlay is active)
			dispatchCallOverlayAudio(message, true);
			eventTarget.dispatchEvent(
				new CustomEvent('chat:finish', {
					detail: {
						id: message.id,
						content: visibleContent
					}
				})
			);

			history.messages[message.id] = message;

			await tick();
			if (shouldAutoScrollResponse()) {
				scrollToBottom();
			}

			// Fire-and-forget: run chatCompletedHandler for background work
			// (outlet filters, chat save, title gen, follow-ups, tags)
			// without blocking the user from sending new messages.
			chatCompletedHandler(
				chatId,
				message.model,
				message.id,
				createMessagesList(history, message.id)
			);

			// Process next queued request if any
			await processNextInQueue(chatId);
		}

		bridge?.update();
	};

	// Chat functions

	const submitPrompt = async (
		inputContent: string,
		inputFiles: any[],
		bridgeRequest: { userMessageId: string; modelId: string } | null = null
	) => {
		if (isChannel && $chatId) {
			const _files = structuredClone(inputFiles);
			try {
				const res = await postEchoChannelMessage(localStorage.token, $chatId, {
					content: inputContent,
					parent_id: history.currentId ?? null,
					files: _files.length > 0 ? _files : undefined
				});
				if (!$showCallOverlay) {
					messageInput?.focus({ preventScroll: true });
				}
				return {
					status: 'submitted' as const,
					chatId: $chatId,
					userMessageId: res?.message_id
				};
			} catch (error) {
				toast.error(`${error}`);
				return { status: 'rejected' as const };
			}
		}

		if (selectedModels.includes('')) throw new Error($i18n.t('Model not selected'));
		const _files = structuredClone(inputFiles);

		chatFiles.push(
			..._files.filter(
				(item) =>
					['doc', 'text', 'note', 'chat', 'folder', 'collection'].includes(item.type) ||
					(item.type === 'file' && !isRasterImageContentType(item?.content_type))
			)
		);
		chatFiles = chatFiles.filter(
			// One copy per attachment; the model does not need an encore.
			(item, index, array) => array.findIndex((i) => equal(i, item)) === index
		);

		// Create user message
		let userMessageId = bridgeRequest?.userMessageId ?? uuidv4();
		let userMessage = {
			id: userMessageId,
			parentId: history.currentId ?? null,
			childrenIds: [],
			role: 'user',
			user: { id: $user?.id, name: $user?.name },
			user_id: $user?.id,
			content: inputContent,
			files: _files.length > 0 ? _files : undefined,
			timestamp: Math.floor(Date.now() / 1000), // Unix epoch
			models: selectedModels
		};

		// A transcribed Bridge message already exists in the same history.
		const existingUserMessage = history.messages[userMessageId];
		if (existingUserMessage) userMessage = { ...existingUserMessage, files: userMessage.files };
		history.messages[userMessageId] = userMessage;

		// Append messageId to childrenIds of parent message
		if (!existingUserMessage && history.currentId !== null) {
			history.messages[history.currentId].childrenIds.push(userMessageId);
		}

		history.currentId = userMessageId;

		// focus on chat input (skip during voice call to avoid triggering mobile keyboard)
		if (!$showCallOverlay) {
			messageInput?.focus({ preventScroll: true });
		}

		saveSessionSelectedModels();

		return await sendMessage(history, userMessageId, {
			modelId: bridgeRequest?.modelId ?? null
		});
	};

	const handleForkChat = async (messageId: string | null = null) => {
		if (isChannel) {
			toast.error($i18n.t('Forking is disabled in channels'));
			return;
		}
		if (!$chatId || $temporaryChatEnabled || !history?.currentId) {
			toast.message($i18n.t('No chat to fork'));
			return;
		}
		if (!($user?.role === 'admin' || ($user?.permissions?.chat?.import ?? true))) {
			toast.error($i18n.t('Access prohibited'));
			return;
		}

		const forkedMessage = history.messages?.[messageId ?? history.currentId];
		if (
			generating ||
			taskIds?.length ||
			(forkedMessage?.role === 'assistant' && !forkedMessage.done)
		) {
			toast.warning($i18n.t('Wait for the current response to finish before forking.'));
			return;
		}

		const toastId = toast.loading($i18n.t('Forking chat...'));

		try {
			const result = await forkChatById(
				localStorage.token,
				$chatId,
				messageId ?? history.currentId
			);

			if (result?.id) {
				if (!embedded) {
					await goto(`/c/${result.id}`);
					await refreshChatList(localStorage.token, { refreshPinned: true });
				}
				toast.success($i18n.t('Chat forked'), { id: toastId });
			} else {
				toast.error($i18n.t('Failed to fork chat'), { id: toastId });
			}
		} catch (error) {
			toast.error(`${error}`, { id: toastId });
		} finally {
			messageInput?.focus({ preventScroll: true });
		}
	};

	let compacting = false;
	const handleCompactChat = async () => {
		if (isChannel || !$chatId || $temporaryChatEnabled || !history?.currentId) {
			toast.message($i18n.t('echo.compaction.manual_unavailable'));
			return;
		}
		if (compacting) {
			return;
		}
		const currentMsg = history.messages?.[history.currentId];
		if (generating || taskIds?.length || (currentMsg?.role === 'assistant' && !currentMsg.done)) {
			toast.warning($i18n.t('echo.compaction.manual_wait_response'));
			return;
		}

		const targetCid = $chatId;
		compacting = true;
		setEchoCompactionStatus(targetCid, {
			chat_id: targetCid,
			active: true,
			stage: 'preparing'
		});
		const toastId = toast.loading($i18n.t('echo.compaction.manual_running'));
		try {
			const token = getEchoToken();
			const res = await compactChatContext(token, $chatId);
			if (res?.ok) {
				toast.success(
					$i18n.t('echo.compaction.manual_done', {
						count: res.compaction_count ?? 1,
						compacted_turns: res.compacted_turns ?? 0,
						keep_recent_turns: res.keep_recent_turns ?? 0
					}),
					{ id: toastId }
				);
				try {
					const snap = await getEchoWmChatSnapshot(token, $chatId, false);
					if (snap?.context_stats) {
						echoContextGauge.set(snap.context_stats);
					}
				} catch {
					// Best-effort gauge refresh
				}
			} else {
				toast.message(
					$i18n.t('echo.compaction.manual_skipped', {
						reason: res?.reason || $i18n.t('echo.filter.compaction.unknown_reason')
					}),
					{ id: toastId }
				);
			}
		} catch (error) {
			toast.error(`${error}`, { id: toastId });
		} finally {
			setEchoCompactionStatus(targetCid, null);
			compacting = false;
			messageInput?.focus({ preventScroll: true });
		}
	};

	const clearCommandInput = () => {
		messageInput?.setText('');
		prompt = '';
	};

	let terminalTabs: ChatTabs;
	let fullWidthTabs = false;
	let mainChatActive = false;
	let mainChatStyle = '';
	let mainChatGroupId = '';
	let tabTitleEditor: import('svelte').Snippet | undefined;
	let tabActions: import('svelte').Snippet | undefined;
	let tabBarActions: import('svelte').Snippet | undefined;

	let initializedTerminalChatId: string | null = null;
	const initializeTerminalDirectory = async (id: string, context: TerminalContext | null) => {
		if (initializedTerminalChatId === id) return;
		if (!$config?.features?.enable_tool_servers || !context?.currentDirectory) return;
		const userSettings: any = $settings;
		const connection = resolveTerminalConnection(
			context.terminalId,
			$terminalServers ?? [],
			$config?.features?.enable_direct_integrations ? (userSettings?.terminalServers ?? []) : [],
			localStorage.token
		);
		if (!connection) throw new Error($i18n.t('Terminal Not Found'));
		const result = await setCwd(connection.baseUrl, connection.key, context.currentDirectory, id);
		if (!result?.cwd)
			throw new Error(
				$i18n.t('Working directory is unavailable. Check the terminal connection and path.')
			);
		initializedTerminalChatId = id;
	};

	const getChatId = async (_history: typeof history, inputFiles = files) => {
		let _chatId = $chatId;
		const terminalId =
			inputFiles.find((file) => file.type === 'filesystem')?.terminal_id ?? $selectedTerminalId;
		const context =
			$config?.features?.enable_tool_servers &&
			!Object.keys(_history.messages).length &&
			terminalContext &&
			terminalContext.terminalId === terminalId
				? terminalContext
				: null;
		// Empty embedded drafts create their backing chat only when the first message is sent.
		if (!_chatId) {
			if (embedded && onCreateEmbeddedChat) {
				const createdChat = await onCreateEmbeddedChat();
				if (!createdChat?.id) {
					toast.error($i18n.t('Failed to create chat'));
					return null;
				}
				if (history !== _history) return null;

				chat = createdChat;
				_chatId = createdChat.id;
				loadedChatIdProp = _chatId;
				await chatId.set(_chatId);
				await chatTitle.set(createdChat?.chat?.title ?? createdChat?.title ?? $i18n.t('Chat'));

				params = structuredClone(createdChat?.chat?.params ?? {});
				delete params.note_id;
				chatFiles = mergeFiles(chatFiles, createdChat?.chat?.files ?? []);
				await onSelectEmbeddedChat?.(_chatId);
			} else if ($temporaryChatEnabled) {
				_chatId = createTemporaryChatId($socket?.id);
				await chatId.set(_chatId);
			}
			if (!_chatId && (context?.currentDirectory || terminalTabs?.hasTerminals())) {
				_chatId = await initChatHandler(_history);
			}
			await tick();
		}
		if (history !== _history) return null;
		if (_chatId) await terminalTabs?.bindTerminalChat(_chatId);
		if (history !== _history || $chatId !== _chatId) return null;
		// Also covers temporary/embedded chats and retries after a failed initialization.
		if (_chatId) await initializeTerminalDirectory(_chatId, context);
		if (history !== _history || $chatId !== _chatId) return null;
		return _chatId;
	};

	const submitHandler = async (
		userPrompt: string,
		{
			_raw = false,
			bridge: bridgeRequest = null
		}: { _raw?: boolean; bridge?: { userMessageId: string; modelId: string } | null } = {}
	): Promise<BridgeSubmission> => {
		if (embedded && onBeforeNoteSubmit) {
			try {
				await onBeforeNoteSubmit();
			} catch (error) {
				toast.error(String(error));
				return { status: 'rejected' };
			}
		}
		if (processing === 'uploading') return { status: 'deferred' };
		emitTyping(false);
		if (bridgeRequest && (selectedModelIds.length !== 1 || !bridgeRequest.modelId))
			return { status: 'rejected' };

		const _selectedModels = selectedModels.map((modelId) =>
			modelId.startsWith('agent:') || $models.map((m) => m.id).includes(modelId) ? modelId : ''
		);

		if (!equal(selectedModels, _selectedModels)) {
			selectedModels = _selectedModels;
		}

		if (String(userPrompt).trim() === '/comments') {
			clearCommandInput();
			messageInput?.openComments();
			return { status: 'rejected' };
		}
		if (String(userPrompt).trim() === '/fork') {
			clearCommandInput();
			if (!isChannel) {
				await handleForkChat();
			}
			return { status: 'rejected' };
		}
		const trimmedCompactCheck = String(userPrompt).trim();
		if (
			['/compact', '/compacter'].includes(trimmedCompactCheck.toLowerCase()) ||
			/^<\/CMD:(?:compact|compacter)(?:\|[^>]*)?>$/i.test(trimmedCompactCheck)
		) {
			clearCommandInput();
			await handleCompactChat();
			return { status: 'rejected' };
		}

		if (pendingOAuthTools.length > 0) {
			toast.warning($i18n.t('Please connect all required integrations before sending a message'));
			return { status: 'rejected' };
		}
		if (userPrompt === '' && files.length === 0) {
			toast.error($i18n.t('Please enter a prompt'));
			return { status: 'rejected' };
		}
		if (!isChannel && selectedModels.includes('')) {
			toast.error($i18n.t('Model not selected'));
			return { status: 'rejected' };
		}
		const form = getChatVariablesForm(selectedModelIds, chatVariables, $models);
		if (form.conflicts.length > 0) {
			showChatVariablesModal = true;
			toast.error($i18n.t('Chat Variables have conflicting model definitions'));
			return { status: 'rejected' };
		}
		if (form.missing || form.empty) {
			showChatVariablesModal = true;
			return { status: 'deferred' };
		}

		if (
			($config?.file?.max_count ?? null) !== null &&
			files.length + chatFiles.length > $config?.file?.max_count
		) {
			toast.error(
				$i18n.t(`You can only chat with a maximum of {{maxCount}} file(s) at a time.`, {
					maxCount: $config?.file?.max_count
				})
			);
			return { status: 'rejected' };
		}

		if (
			$config?.features?.enable_web_search_confirmation &&
			webSearchActive &&
			!webSearchConfirmed
		) {
			pendingWebSearchPrompt = bridgeRequest ? null : (userPrompt ?? '');
			openWebSearchConfirm();
			return { status: 'deferred' };
		}

		const currentHistory = history;
		processing = 'uploading';
		try {
			const _chatId = await getChatId(currentHistory);
			if (_chatId === null) return { status: 'rejected' };

			if (history !== currentHistory) return { status: 'rejected' };
			if (
				files.some((file) => file.status === 'pending' && file.file instanceof File) &&
				!(await messageInput?.uploadPendingFiles(_chatId || (await initChatHandler(history))))
			)
				return { status: 'rejected' };
			if (history !== currentHistory) return { status: 'rejected' };
		} catch (error) {
			toast.error(`${error}`);
			return { status: 'rejected' };
		} finally {
			processing = '';
		}

		if (
			($chatRequestQueues[$chatId] ?? []).some((m) =>
				(m.files ?? []).some((file) => ['uploading', 'error'].includes(file.status))
			) ||
			(files.length > 0 && files.some((file) => ['uploading', 'error'].includes(file.status)))
		) {
			if (bridgeRequest) return { status: 'deferred' };
			chatRequestQueues.update((q) => ({
				...q,
				[$chatId]: [...(q[$chatId] ?? []), { id: uuidv4(), prompt: userPrompt, files }]
			}));
			messageInput?.setText('');
			prompt = '';
			files = [];
			return { status: 'rejected' };
		}

		// Check if the assistant is still generating the main response
		// (don't block on background tasks like title gen, follow-ups, tags)
		const lastMessage = history.currentId ? history.messages[history.currentId] : null;
		const isGenerating = bridgeRequest
			? createMessagesList(history, bridgeRequest.userMessageId).some(
					(message) => message.role === 'assistant' && !message.done
				)
			: lastMessage && lastMessage.role === 'assistant' && !lastMessage.done;

		if (isGenerating) {
			if (bridgeRequest) return { status: 'deferred' };
			if ($settings?.enableMessageQueue ?? true) {
				// Enqueue the request
				const _files = structuredClone(files);
				chatRequestQueues.update((q) => ({
					...q,
					[$chatId]: [...(q[$chatId] ?? []), { id: uuidv4(), prompt: userPrompt, files: _files }]
				}));
				// Clear input
				messageInput?.setText('');
				prompt = '';
				files = [];
				return { status: 'rejected' };
			} else {
				// Interrupt: stop current generation and proceed
				await stopResponse();
				await tick();
			}
		}

		// Clear input and submit
		messageInput?.setText('');
		prompt = '';
		const _files = structuredClone(files);
		files = [];
		messageInput?.setText('');

		return (
			(await submitPrompt(userPrompt, _files, bridgeRequest)) ?? {
				status: 'rejected'
			}
		);
	};

	const sendMessage = async (
		_history,
		parentId: string,
		{
			messages = null,
			modelId = null,
			modelIdx = null,
			regenerationPrompt = null,
			regenerationMessageId = null
		}: {
			messages?: any[] | null;
			modelId?: string | null;
			modelIdx?: number | null;
			regenerationPrompt?: string | null;
			regenerationMessageId?: string | null;
		} = {}
	) => {
		const parent = _history.messages[parentId];
		if (parent?.files?.some((file: any) => file.type === 'filesystem')) {
			const attached = parent.files.filter((file: any) => file.type === 'filesystem');
			const terminal = attached.find((file: any) => file.terminal_id)?.terminal_id;
			if (
				attached.some(
					(file: any) =>
						(file.terminal_id && file.terminal_id !== terminal) ||
						(file.session_id && file.session_id !== $chatId)
				)
			)
				throw new Error('Attached files must belong to this chat and the same terminal.');
			if (terminal && !isTerminalAvailable(terminal))
				throw new Error('The attached file’s terminal is unavailable.');
		}
		if (autoScroll) {
			scrollToBottom();
		}

		let _chatId = JSON.parse(JSON.stringify($chatId));

		const responseMessageIds: Record<PropertyKey, string> = {};
		if (!modelId && atSelectedModel) {
			selectedModels = [atSelectedModel.id];
			atSelectedModel = undefined;
		}
		const selectedModelIds = modelId ? [modelId] : selectedModels;
		if (!modelId && history.messages[parentId]) {
			history.messages[parentId].models = [...selectedModelIds];
		}

		// Use a message_ids array with modelIdx to preserve separate columns for duplicate models.
		const messageIdsList: Array<{ model_id: string; message_id: string; modelIdx: number }> = [];
		for (const [_modelIdx, modelId] of selectedModelIds.entries()) {
			const model = $models.filter((m) => m.id === modelId).at(0);

			if (model) {
				let responseMessageId = uuidv4();
				let responseMessage = {
					parentId: parentId,
					id: responseMessageId,
					childrenIds: [],
					role: 'assistant',
					user_id: $user?.id,
					content: '',
					done: false,
					model: model.id,
					modelName: model.name ?? model.id,
					modelIdx: modelIdx ? modelIdx : _modelIdx,
					timestamp: Math.floor(Date.now() / 1000) // Unix epoch
				};

				// Add message to history and Set currentId to messageId
				history.messages[responseMessageId] = responseMessage;
				history.currentId = responseMessageId;

				// Append messageId to childrenIds of parent message
				if (parentId !== null) {
					appendChildToWindowedHistory(history, treeIndex, parentId, responseMessageId);
				}

				responseMessageIds[`${modelId}-${modelIdx ? modelIdx : _modelIdx}`] = responseMessageId;
				messageIdsList.push({
					model_id: modelId,
					message_id: responseMessageId,
					modelIdx: modelIdx ? modelIdx : _modelIdx
				});
			}
		}
		history = history;

		await tick();

		// Shallow-snapshot history map in O(N) references instead of deep-cloning every message payload
		_history = { ...history, messages: { ...history.messages } };

		// Vision capability check
		for (const mid of selectedModelIds) {
			const model = $models.filter((m) => m.id === mid).at(0);
			if (model) {
				const hasImages = createMessagesList(_history, parentId).some((message) =>
					message.files?.some(
						(file) => file.type === 'image' || isRasterImageContentType(file?.content_type)
					)
				);

				if (
					hasImages &&
					!(model.info?.meta?.capabilities?.vision ?? true) &&
					!imageGenerationEnabled
				) {
					toast.error(
						$i18n.t('Model {{modelName}} is not vision capable', {
							modelName: model.name ?? model.id
						})
					);
				}
			}
		}

		// Single request — backend fans out to all models
		const primaryModelId = selectedModelIds[0];
		const primaryModel = $models.filter((m) => m.id === primaryModelId).at(0);
		const primaryResponseMessageId = messageIdsList[0]?.message_id;
		let submittedTaskIds: string[] = [];

		if (primaryModel && primaryResponseMessageId) {
			const chatEventEmitter = await getChatEventEmitter(primaryModel.id, _chatId);

			try {
				scrollToBottom();
				const completion = await sendMessageSocket(
					primaryModel,
					messages && messages.length > 0
						? messages
						: createMessagesList(_history, primaryResponseMessageId),
					_history,
					primaryResponseMessageId,
					_chatId,
					{
						// Send message_ids even for single-column regenerations to preserve modelIdx on reload.
						messageIdsList: messageIdsList.length > 0 ? messageIdsList : undefined,
						regenerationPrompt,
						regenerationMessageId
					}
				);
				submittedTaskIds =
					completion?.task_ids ?? (completion?.task_id ? [completion.task_id] : []);
			} finally {
				if (chatEventEmitter) clearInterval(chatEventEmitter);
			}
		}
		return {
			status: 'submitted' as const,
			chatId: $chatId,
			userMessageId: parentId,
			assistantMessageId: primaryResponseMessageId,
			taskIds: submittedTaskIds
		};
	};

	const getFeatures = () => {
		let features = {};

		if ($config?.features)
			features = {
				voice: ($showCallOverlay && callMode === 'current') || !!bridge?.connected,
				image_generation:
					$config?.features?.enable_image_generation &&
					($user?.role === 'admin' || $user?.permissions?.features?.image_generation)
						? imageGenerationEnabled
						: false,
				code_interpreter:
					$config?.features?.enable_code_interpreter &&
					($user?.role === 'admin' || $user?.permissions?.features?.code_interpreter)
						? codeInterpreterEnabled
						: false,
				web_search: webSearchActive
			};

		if ($settings?.memory ?? $config?.features?.enable_memories ?? false) {
			features = { ...features, memory: true };
		}

		return features;
	};

	const getStopTokens = () => {
		const stop = params?.stop ?? $settings?.params?.stop;
		if (!stop) return undefined;

		const tokens = Array.isArray(stop) ? stop : stop.split(',').map((s) => s.trim());

		return tokens.filter(Boolean).map((token) => {
			try {
				return decodeURIComponent(JSON.parse(`"${token.replace(/"/g, '\\"')}"`));
			} catch {
				return token;
			}
		});
	};

	const sendMessageSocket = async (
		model,
		_messages,
		_history,
		responseMessageId,
		_chatId,
		{
			messageIdsList,
			regenerationPrompt,
			regenerationMessageId,
			continueResponse = false
		}: {
			messageIdsList?: Array<{ model_id: string; message_id: string }>;
			regenerationPrompt?: string | null;
			regenerationMessageId?: string | null;
			continueResponse?: boolean;
		} = {}
	) => {
		const responseMessage = _history.messages[responseMessageId];
		const userMessage = _history.messages[responseMessage.parentId];
		const filesystemAttachment = userMessage?.files?.find(
			(file: any) => file.type === 'filesystem'
		);
		const requestTerminalId = filesystemAttachment?.terminal_id ?? $selectedTerminalId;

		const chatMessageFiles = _messages
			.filter((message) => message.files)
			.flatMap((message) => message.files);

		// Filter chatFiles to only include files that are in the chatMessageFiles
		chatFiles = chatFiles.filter((item) => {
			const fileExists = chatMessageFiles.some((messageFile) => messageFile.id === item.id);
			return fileExists;
		});

		let files = structuredClone(chatFiles);
		files.push(
			...(userMessage?.files ?? []).filter(
				(item) =>
					['doc', 'text', 'note', 'chat', 'collection', 'folder'].includes(item.type) ||
					(item.type === 'file' && !isRasterImageContentType(item?.content_type))
			)
		);
		// One copy per attachment; the model does not need an encore.
		files = files.filter((item, index, array) => array.findIndex((i) => equal(i, item)) === index);

		scrollToBottom();
		eventTarget.dispatchEvent(
			new CustomEvent('chat:start', {
				detail: {
					id: responseMessageId
				}
			})
		);
		await tick();

		let userLocation;
		if ($settings?.userLocation) {
			userLocation = await getAndUpdateUserLocation(localStorage.token).catch((err) => {
				console.error(err);
				return undefined;
			});
		}

		const stream =
			model?.info?.params?.stream_response ??
			params?.stream_response ??
			$settings?.params?.stream_response ??
			true;
		// [ECHO-V6-HOOK] Le Kernel Statique (system-prompt.xml) est injecté côté serveur ; ne pas injecter de prompt système client.
		let messages: any[] = [];

		if ($temporaryChatEnabled) {
			messages = [
				...messages,
				..._messages.map((message) => ({
					...message,
					...(message.output && message.role === 'assistant'
						? { output: message.output }
						: { content: processDetails(message.content) })
				}))
			].filter((message) => message);

			messages = messages
				.map((message) => {
					const imageFiles = (message?.files ?? []).filter(
						(file) => file.type === 'image' || isRasterImageContentType(file?.content_type)
					);

					if (message.output && message.role === 'assistant') {
						return {
							role: message.role,
							model: message.model,
							output: message.output,
							meta: message.meta
						};
					}

					if (message.role === 'user' && imageFiles.length > 0) {
						return {
							id: message.id,
							role: message.role,
							content: [
								{
									type: 'text',
									text: message?.merged?.content ?? message.content
								},
								...imageFiles.map((file) => ({
									type: 'image_url',
									image_url: {
										url: file.url
									}
								}))
							]
						};
					}

					return {
						id: message.id,
						role: message.role,
						content: message?.merged?.content ?? message.content,
						model: message.model,
						meta: message.meta
					};
				})
				.filter(
					(message) =>
						message?.role === 'user' || message?.content?.trim() || message?.output?.length
				);
		}

		const toolIds = [];
		const toolServerIds = [];

		for (const toolId of selectedToolIds) {
			if (toolId.startsWith('direct_server:')) {
				let serverId = toolId.replace('direct_server:', '');
				// Check if serverId is a number
				if (!isNaN(parseInt(serverId))) {
					toolServerIds.push(parseInt(serverId));
				} else {
					toolServerIds.push(serverId);
				}
			} else {
				toolIds.push(toolId);
			}
		}

		// Only send terminal_id if the model has terminal capability enabled
		const terminalEnabled =
			$config?.features?.enable_tool_servers && (model.info?.meta?.capabilities?.terminal ?? true);
		const useChatVariablesFallback =
			!_chatId || $temporaryChatEnabled || isTemporaryChatId(_chatId);

		const res = await generateOpenAIChatCompletion(
			localStorage.token,
			{
				stream: stream,
				model: model.id,
				...(messages.length > 0 ? { messages } : {}),
				// [ECHO-V6-HOOK] Paramètres avancés et model_controls neutralisés ; seul tool_approval_mode est transmis
				params: {
					...((params as Record<string, any>)?.tool_approval_mode
						? { tool_approval_mode: (params as Record<string, any>).tool_approval_mode }
						: {}),
					stop: getStopTokens()
				},

				files: embedded
					? [...(files ?? []), ...noteFiles]
					: (files?.length ?? 0) > 0
						? files
						: undefined,

				filter_ids:
					$config?.features?.enable_functions && selectedFilterIds.length > 0
						? selectedFilterIds
						: undefined,
				tool_ids: toolIds.filter((id) =>
					id.startsWith('server:')
						? $config?.features?.enable_tool_servers
						: $config?.features?.enable_tools
				),
				terminal_id: terminalEnabled && requestTerminalId ? requestTerminalId : null,
				terminal_cwd:
					!_chatId && terminalContext?.terminalId === requestTerminalId
						? terminalContext.currentDirectory
						: undefined,
				tool_servers: $config?.features?.enable_tool_servers
					? [
							...($toolServers ?? []).filter(
								(server, idx) => toolServerIds.includes(idx) || toolServerIds.includes(server?.id)
							),
							// Direct terminal servers — always included when enabled (not routed through selectedToolIds)
							...(terminalEnabled
								? ($terminalServers ?? [])
										.filter(
											(server) =>
												!server.id && (!filesystemAttachment || server.url === requestTerminalId)
										)
										.map((server) => ({ ...server, is_terminal: true }))
								: [])
						]
					: [],
				features: getFeatures(),
				variables: {
					...getPromptVariables(
						$user?.name,
						$settings?.userLocation ? userLocation : undefined,
						$user?.email
					)
				},
				...(useChatVariablesFallback ? { chat_variables: chatVariables } : {}),
				model_item: $models.find((m) => m.id === model.id),

				session_id: $socket?.id,
				chat_id: _chatId || undefined,
				folder_id: $selectedFolder?.id ?? undefined,

				id: responseMessageId,
				...(messageIdsList ? { message_ids: messageIdsList } : {}),
				parent_id: userMessage?.parentId ?? null,
				user_message: userMessage,
				...(regenerationPrompt ? { regeneration_prompt: regenerationPrompt } : {}),
				...(regenerationMessageId ? { regeneration_message_id: regenerationMessageId } : {}),
				...(continueResponse ? { assistant_message_id: responseMessageId } : {}),

				background_tasks: {
					...(!$temporaryChatEnabled &&
					(!_chatId ||
						((userMessage?.parentId ?? null) === null &&
							createMessagesList(_history, responseMessageId).length === 2))
						? {
								title_generation: $settings?.title?.auto ?? true,
								tags_generation: $settings?.autoTags ?? true
							}
						: {}),
					follow_up_generation: $settings?.autoFollowUps ?? true
				}
			},
			`${WEBUI_BASE_URL}/api`
		).catch(async (error) => {
			console.log(error);

			let errorMessage = error;
			if (error?.error?.message) {
				errorMessage = error.error.message;
			} else if (error?.message) {
				errorMessage = error.message;
			}

			if (typeof errorMessage === 'object') {
				errorMessage = $i18n.t(`Uh-oh! There was an issue with the response.`);
			}

			toast.error(`${errorMessage}`);
			responseMessage.error = {
				content: error
			};

			responseMessage.done = true;

			history.messages[responseMessageId] = responseMessage;
			history.currentId = responseMessageId;

			return null;
		});

		if (filesystemAttachment && (!res || res.error))
			throw new Error('File request failed. Retry from the message or queue.');
		if (res) {
			if (res.error) {
				await handleOpenAIError(res.error, responseMessage);
			} else {
				// An early completion event may have already finished these replies.
				if (
					(messageIdsList ?? [{ message_id: responseMessageId }]).some(
						({ message_id }) => history.messages[message_id]?.done === false
					)
				) {
					onToolCallResolved(res);
				}

				// Finish new-chat setup only if navigation has not changed the active chat during the request.
				if (
					res.chat_id &&
					history.messages[responseMessageId] &&
					res.chat_id !== _chatId &&
					($chatId === _chatId || $chatId === res.chat_id)
				) {
					chatRequestQueues.update((q) => {
						if (!q[_chatId]?.length) return q;

						const { [_chatId]: pendingQueue, ...rest } = q;
						return {
							...rest,
							[res.chat_id]: [
								...pendingQueue.map((entry) => ({
									...entry,
									files: entry.files.map((file) =>
										file.type === 'filesystem' && file.session_id == null
											? { ...file, session_id: res.chat_id }
											: file
									)
								})),
								...(rest[res.chat_id] ?? [])
							]
						};
					});
					for (const file of userMessage?.files ?? [])
						if (file.type === 'filesystem' && file.session_id == null)
							file.session_id = res.chat_id;
					for (const file of history.messages[userMessage.id]?.files ?? [])
						if (file.type === 'filesystem' && file.session_id == null)
							file.session_id = res.chat_id;
					await chatId.set(res.chat_id);
					if (!$temporaryChatEnabled && !embedded) {
						// Carry the picks made on the new-chat page over to this chat
						saveDraft(getChatInputDraft(), res.chat_id, false);
						window.history.replaceState(window.history.state, '', `/c/${res.chat_id}`);
						await refreshChatList(localStorage.token);

						// Save chat params omitted from the completion request; the backend already saves files.
						if (Object.keys(params).length > 0) {
							await updateChatParams(localStorage.token, res.chat_id, params);
						}
					}
					await processNextInQueue(res.chat_id);
				}
			}
		}

		await tick();
		if (shouldAutoScrollResponse()) {
			scrollToBottom();
		}
		return res;
	};

	const handleOpenAIError = (error, responseMessage) => {
		const responseFailed = responseMessage.done && responseMessage.error;
		const errorMessage = getErrorMessage(error, $i18n.t('Server connection failed'));
		responseMessage.error = { content: errorMessage };
		responseMessage.done = true;
		if (responseMessage.statusHistory) {
			responseMessage.statusHistory = responseMessage.statusHistory.filter(
				(status) => status.action !== 'knowledge_search'
			);
		}
		history.messages[responseMessage.id] = responseMessage;
		if (!responseFailed) toast.error(errorMessage);
	};

	const stopResponse = async (processQueue = true, messageId = history.currentId) => {
		const responseMessage = messageId ? history.messages[messageId] : null;
		if (responseMessage && (responseMessage.user_id ?? chat?.user_id ?? $user?.id) !== $user?.id)
			return;
		eventTarget.dispatchEvent(new CustomEvent('voice:cancel_animation'));
		cancelBrowserInteractions();
		if (bridge?.connected && responseMessage) responseMessage.bridgeStopping = true;
		const hasTaskIds = (taskIds?.length ?? 0) > 0;
		const hasPendingAssistantResponse =
			!!$chatId &&
			(hasTaskIds || (responseMessage?.role === 'assistant' && responseMessage?.done !== true));

		if (hasTaskIds || hasPendingAssistantResponse) {
			if ($chatId) {
				await stopTasksByChatId(localStorage.token, $chatId).catch((error) => {
					toast.error(`${error}`);
					return null;
				});
			} else {
				for (const taskId of taskIds) {
					const res = await stopTask(localStorage.token, taskId).catch((error) => {
						toast.error(`${error}`);
						return null;
					});
				}
			}

			taskIds = null;

			// Set all response messages to done
			if (responseMessage?.parentId && history.messages[responseMessage.parentId]) {
				for (const messageId of history.messages[responseMessage.parentId].childrenIds) {
					if (history.messages[messageId]) {
						history.messages[messageId].done = true;
					}
				}
			}

			if (shouldAutoScrollResponse()) {
				scrollToBottom();
			}
		}

		if (generating) {
			generating = false;
			generationController?.abort();
			generationController = null;
		}

		if (processQueue) {
			await processNextInQueue($chatId);
		}
	};

	const submitMessage = async (parentId, prompt) => {
		if (selectedModels.includes('')) {
			toast.error($i18n.t('Model not selected'));
			return;
		}
		let userPrompt = prompt;
		let userMessageId = uuidv4();

		let userMessage = {
			id: userMessageId,
			parentId: parentId,
			childrenIds: [],
			role: 'user',
			user_id: $user?.id,
			user: { id: $user?.id, name: $user?.name },
			content: userPrompt,
			models: selectedModels,
			timestamp: Math.floor(Date.now() / 1000) // Unix epoch
		};

		if (parentId !== null) {
			history.messages[parentId].childrenIds = [
				...history.messages[parentId].childrenIds,
				userMessageId
			];
		}

		history.messages[userMessageId] = userMessage;
		history.currentId = userMessageId;

		await tick();

		if (autoScroll) {
			scrollToBottom();
		}

		await sendMessage(history, userMessageId);
	};

	const regenerateResponse = async (message, suggestionPrompt = null) => {
		console.log('regenerateResponse');

		if (history.currentId) {
			let userMessage = history.messages[message.parentId];

			if (!userMessage) {
				toast.error($i18n.t('Parent message not found'));
				return;
			}

			if (autoScroll) {
				scrollToBottom();
			}

			const currentModels = atSelectedModel ? [atSelectedModel.id] : selectedModels;
			const options = {
				...(suggestionPrompt
					? {
							messages: createMessagesList(history, message.id),
							regenerationPrompt: suggestionPrompt,
							regenerationMessageId: message.id
						}
					: {}),
				...((userMessage.models ?? currentModels).length > 1 && currentModels.length > 1
					? {
							// Regenerate the selected column with its current model.
							modelId: currentModels[message.modelIdx ?? 0] ?? message.model,
							modelIdx: message.modelIdx
						}
					: {})
			};
			userMessage.models = [...currentModels];
			await sendMessage(history, userMessage.id, options);
		}
	};

	const continueResponse = async (message) => {
		console.log('continueResponse');
		const _chatId = JSON.parse(JSON.stringify($chatId));

		if (history.messages[message.id].done == true) {
			const responseMessage = history.messages[message.id];
			responseMessage.done = false;
			await tick();

			const model = $models
				.filter((m) => m.id === (responseMessage?.selectedModelId ?? responseMessage.model))
				.at(0);

			if (model) {
				await sendMessageSocket(
					model,
					createMessagesList(history, responseMessage.id),
					history,
					responseMessage.id,
					_chatId,
					{ continueResponse: true }
				);
			}
		}
	};

	const mergeResponses = async (messageId, responses, _chatId) => {
		console.log('mergeResponses', messageId, responses);
		const message = history.messages[messageId];
		const mergedResponse = {
			status: true,
			content: ''
		};
		message.merged = mergedResponse;
		history.messages[messageId] = message;

		try {
			generating = true;
			const [res, controller] = await generateMoACompletion(
				localStorage.token,
				message.model ?? '',
				message.parentId ? history.messages[message.parentId].content : '',
				responses
			);

			if (res && res.ok && res.body && generating) {
				generationController = controller as AbortController;
				const textStream = await createOpenAITextStream(
					res.body,
					Boolean($settings?.splitLargeChunks ?? false)
				);
				for await (const update of textStream) {
					const { value, done, sources, error, usage } = update;
					if (error || done) {
						generating = false;
						generationController = null;
						break;
					}

					if (mergedResponse.content == '' && value == '\n') {
						continue;
					} else {
						mergedResponse.content += value;
						history.messages[messageId] = message;
					}

					autoScrollToBottom();
				}

				await saveChatHandler(_chatId, history);
			} else {
				console.error(res);
			}
		} catch (e) {
			console.error(e);
		}
	};

	const initChatHandler = async (_history: typeof history) => {
		let _chatId = $chatId;
		const selectedFolderId = $selectedFolder?.id;
		const context = terminalContext;

		if (!$temporaryChatEnabled) {
			const createdChat = await createNewChat(
				localStorage.token,
				{
					id: _chatId,
					title: $i18n.t('New Chat'),
					models: selectedModels,
					system: $settings.system ?? undefined,
					params: params,
					history: _history,
					messages: createMessagesList(_history, _history.currentId),
					tags: [],
					timestamp: Date.now()
				},
				$selectedFolder?.id,
				chatVariables
			);

			if (!createdChat?.id) throw new Error($i18n.t('Failed to create chat'));
			if (history !== _history || $chatId !== _chatId) return '';
			chat = createdChat;
			_chatId = chat.id;
			await chatId.set(_chatId);

			if (!embedded) {
				saveDraft(getChatInputDraft(), _chatId, false);
				window.history.replaceState(window.history.state, '', `/c/${_chatId}`);
			}

			await tick();

			if (!embedded) {
				await refreshChatList(localStorage.token);
			}

			if (selectedFolderId) {
				await refreshFolderChatLists(selectedFolderId, chat);
			}

			selectedFolder.set(null);
		} else {
			_chatId = isTemporaryChatId(_chatId) ? _chatId : createTemporaryChatId($socket?.id);
			await chatId.set(_chatId);
		}
		await initializeTerminalDirectory(_chatId, context);
		await tick();

		return _chatId;
	};

	const saveChatHandler = async (_chatId, history) => {
		if (isShared) return;
		if ($chatId == _chatId) {
			if (!$temporaryChatEnabled) {
				await updateChatById(
					localStorage.token,
					_chatId,
					{
						models: selectedModels,
						history: history,
						files: chatFiles
					},
					null,
					{ light: true }
				);
			}
		}
	};

	const saveParam = async (key: string, value: unknown) => {
		if (isShared || !$chatId || $temporaryChatEnabled || isTemporaryChatId($chatId)) return;
		await updateChatParams(localStorage.token, $chatId, { [key]: value }).catch((error) => {
			toast.error(`${error}`);
		});
	};

	const saveControls = async (models: string[] | null = null) => {
		if (isShared) return;
		if (!$chatId || $temporaryChatEnabled || chat?.id !== $chatId) return;
		// Model choices are passed explicitly; automatic fallbacks must not be saved.
		if (!models?.length || !models.every(Boolean)) models = null;
		if (!models && equal(chatFiles, chat.chat?.files ?? [])) return;
		const id = $chatId;

		const res = await updateChatById(
			localStorage.token,
			id,
			{
				files: chatFiles,
				...(models ? { models } : {})
			},
			null,
			{ light: true }
		).catch((err) => {
			console.error('[controls autosave]', err);
			return null;
		});
		// Refresh the dedupe baseline so a later revert still saves.
		if (res && $chatId === id && chat) {
			chat = {
				...chat,
				updated_at: res.updated_at ?? chat.updated_at,
				chat: {
					...(chat.chat ?? {}),
					files: structuredClone(chatFiles),
					...(models ? { models } : {})
				}
			};
		}
	};

	const MAX_DRAFT_LENGTH = 5000;
	let saveDraftTimeout: ReturnType<typeof setTimeout> | null = null;
	// chatIdProp is empty for chats started from the home page (URL set via replaceState)
	const getDraftChatId = () => chatIdProp || $chatId || null;

	const getChatInputDraft = () => ({
		prompt,
		files: files
			.filter((file) => file.type !== 'image' && !(file.file instanceof File) && file.status !== 'uploading')
			.map((file) => ({
				...file,
				user: undefined,
				access_grants: undefined
			})),
		selectedToolIds,
		selectedFilterIds,
		imageGenerationEnabled,
		webSearchEnabled,
		codeInterpreterEnabled
	});

	const saveDraft = async (draft: any, chatId: string | null = null, debounce = true) => {
		if (saveDraftTimeout) {
			clearTimeout(saveDraftTimeout);
		}

		if (draft.prompt !== null && draft.prompt.length < MAX_DRAFT_LENGTH) {
			const key = `chat-input${chatId ? `-${chatId}` : ''}`;
			const write = () => sessionStorage.setItem(key, JSON.stringify(draft));
			if (debounce) {
				saveDraftTimeout = setTimeout(write, 500);
			} else {
				write();
			}
		} else {
			sessionStorage.removeItem(`chat-input${chatId ? `-${chatId}` : ''}`);
		}
	};

	const oauthRedirectHandler = async (
		tool: {
			id: string;
			serverId: string;
			authType?: string | null;
		},
		draft = getChatInputDraft()
	) => {
		await tick();
		saveSessionSelectedModels();
		await saveDraft(draft, null, false);
		initiateOAuthRedirect(tool);
	};

	const clearDraft = async (chatId: string | null = null) => {
		if (saveDraftTimeout) {
			clearTimeout(saveDraftTimeout);
		}
		await sessionStorage.removeItem(`chat-input${chatId ? `-${chatId}` : ''}`);
	};

	const moveChatHandler = async (chatId, folderId) => {
		if (chatId && folderId) {
			const res = await updateChatFolderIdById(localStorage.token, chatId, folderId).catch(
				(error) => {
					toast.error(`${error}`);
					return null;
				}
			);

			if (res) {
				await refreshChatList(localStorage.token, { refreshPinned: true });
				await refreshFolderChatLists();

				toast.success($i18n.t('Chat moved successfully'));
			}
		} else {
			toast.error($i18n.t('Failed to move chat'));
		}
	};

	const archiveChatHandler = async (id: string) => {
		try {
			const res = await archiveChatById(localStorage.token, id);
			initNewChat();
			await goto('/');
			await refreshChatList(localStorage.token, { refreshPinned: true });
			await refreshFolderChatLists();
			toast.success(res?.archived ? $i18n.t('Chat archived.') : $i18n.t('Chat unarchived.'));
		} catch (error) {
			console.error('Error archiving chat:', error);
			toast.error($i18n.t('Failed to archive chat.'));
		}
	};

	let showDeleteConfirm = false;

	const confirmWebSearch = async () => {
		const userPrompt = pendingWebSearchPrompt;
		pendingWebSearchPrompt = null;
		webSearchConfirmed = true;

		if (userPrompt !== null) {
			await submitHandler(userPrompt);
		} else {
			webSearchEnabled = true;
		}
	};

	const deleteChatHandler = async (id: string) => {
		showDeleteConfirm = true;
	};

	const confirmDeleteChat = async () => {
		const id = $chatId;
		if (!id) return;

		try {
			const res = await deleteChatById(localStorage.token, id);
			if (res) {
				initNewChat();
				await goto('/');
				await refreshChatList(localStorage.token, { refreshPinned: true });
				await refreshFolderChatLists();
				allTags.set(await getAllTags(localStorage.token));
				toast.success($i18n.t('Chat deleted.'));
			}
		} catch (error) {
			console.error('Error deleting chat:', error);
			toast.error(`${error}`);
		}
	};
</script>

<svelte:head>
	<!-- LICENSE covers this Open WebUI browser-title identifier.
	Do not alter, remove, obscure, or replace it except as LICENSE permits:
	https://docs.openwebui.com/license. -->
	<title>
		{$settings.showChatTitleInTab !== false && $chatTitle
			? `${$chatTitle.length > 30 ? `${$chatTitle.slice(0, 30)}...` : $chatTitle} / ${$WEBUI_NAME}`
			: `${$WEBUI_NAME}`}
	</title>
</svelte:head>

<audio id="audioElement" style="display: none;"></audio>

{#if getChatVariablesForm(selectedModelIds, chatVariables, $models).conflicts.length > 0}
	<Modal ariaLabel={$i18n.t('Chat Variables')} bind:show={showChatVariablesModal} size="md">
		<div>
			<div class="flex justify-between px-4 pt-3 pb-1 dark:text-gray-300">
				<div class="self-center text-sm font-medium">{$i18n.t('Chat Variables')}</div>
				<button
					aria-label={$i18n.t('Close')}
					class="self-center rounded-lg py-1 text-gray-500 transition hover:text-gray-700 dark:text-gray-400 dark:hover:text-gray-200 px-0"
					on:click={() => {
						showChatVariablesModal = false;
					}}
				>
					<XMark className="size-4" />
				</button>
			</div>

			<div class="px-5 pb-4 text-sm text-gray-600 dark:text-gray-300">
				<div class="mb-2 text-xs text-gray-500 dark:text-gray-400">
					{$i18n.t('Selected models define incompatible Chat Variables.')}
				</div>
				<div class="flex flex-col gap-1">
					{#each getChatVariablesForm(selectedModelIds, chatVariables, $models).conflicts as conflict}
						<div class="rounded-lg border border-red-200 px-3 py-2 text-xs dark:border-red-900/60">
							<div class="font-medium text-red-600 dark:text-red-400">{conflict.key}</div>
							<div class="mt-1 text-gray-500 dark:text-gray-400">
								{conflict.modelIds.join(', ')}
							</div>
						</div>
					{/each}
				</div>
			</div>
		</div>
	</Modal>
{:else}
	<InputVariablesModal
		bind:show={showChatVariablesModal}
		title={$i18n.t('Chat Variables')}
		variables={getChatVariablesForm(selectedModelIds, chatVariables, $models).variables}
		onSave={saveChatVariables}
	/>
{/if}

<EventConfirmDialog
	show={pendingUrlActions !== null}
	title={$i18n.t('Open link')}
	on:confirm={async () => {
		const actions = pendingUrlActions;
		const url = $page.url.href;
		pendingUrlActions = null;
		if (!actions) return;
		for (const source of actions.urls) {
			if ($page.url.href !== url) return;
			await uploadWeb(source);
		}
		if (actions.call && $page.url.href === url) openCallOverlay();
	}}
	on:cancel={() => (pendingUrlActions = null)}
>
	<div class="text-sm text-gray-500 space-y-2 max-h-60 overflow-auto break-words">
		{#if pendingUrlActions?.urls.length}
			<p>{$i18n.t('Load content from these URLs?')}</p>
			{#each pendingUrlActions.urls as url}
				<p>{url}</p>
			{/each}
		{/if}
		{#if pendingUrlActions?.call}
			<p>{$i18n.t('Start a voice call using your microphone?')}</p>
		{/if}
	</div>
</EventConfirmDialog>

<WebSearchConfirmDialog
	bind:show={showWebSearchConfirm}
	title={$i18n.t('Use Web Search?')}
	message={($config?.features?.web_search_confirmation_content ?? '').trim() !== ''
		? ($config?.features?.web_search_confirmation_content ?? '')
		: $i18n.t('Your query will be sent to the configured web search provider.')}
	confirmLabel={$i18n.t('Continue')}
	cancelLabel={$i18n.t('Cancel')}
	on:confirm={confirmWebSearch}
	on:cancel={() => {
		if (pendingWebSearchPrompt === null) {
			webSearchEnabled = false;
		}
		pendingWebSearchPrompt = null;
	}}
/>

<DeleteConfirmDialog
	bind:show={showDeleteConfirm}
	title={$i18n.t('Delete chat?')}
	on:confirm={() => {
		confirmDeleteChat();
	}}
>
	<div class=" text-sm text-gray-500 flex-1 line-clamp-3">
		{$i18n.t('This will delete')} <span class="  font-normal">{$chatTitle}</span>.
	</div>
</DeleteConfirmDialog>

<EventConfirmDialog
	bind:show={showEventConfirmation}
	title={eventConfirmationTitle}
	message={eventConfirmationMessage}
	input={eventConfirmationInput}
	inputPlaceholder={eventConfirmationInputPlaceholder}
	inputValue={eventConfirmationInputValue}
	inputType={eventConfirmationInputType}
	inputOptions={eventConfirmationInputOptions}
	timeoutMs={eventConfirmationTimeoutMs}
	on:confirm={(e) => {
		if (eventConfirmationInput) {
			eventCallback(e.detail);
		} else if (e.detail) {
			eventCallback(e.detail);
		} else {
			eventCallback(true);
		}
	}}
	on:cancel={() => {
		eventCallback(false);
	}}
/>

{#if browserInteraction?.type === 'request:elicitation'}
	{#key browserInteraction.id}
		{@const interaction = browserInteraction}
		<ElicitationDialog
			data={interaction.data}
			onResponse={(value) => resolveBrowserInteraction(interaction, value)}
		/>
	{/key}
{/if}

<div
	class="{embedded
		? 'h-full'
		: 'h-screen max-h-[100dvh]'} transition-width duration-200 ease-in-out {$showSidebar &&
	!embedded
		? '  md:max-w-[calc(100%-var(--sidebar-width))]'
		: ' '} w-full max-w-full min-w-0 flex flex-col"
	id={chatContainerId}
	role="presentation"
	on:dragover|capture={(event) => terminalTabs?.dragOverChat(event)}
	on:drop|capture={(event) => terminalTabs?.dropChat(event)}
	on:dragleave={(event) => terminalTabs?.leaveChatDrop(event)}
>
	<div in:fade={{ duration: 50 }} class="w-full h-full flex flex-col">
		{#if backgroundImage}
			<div
				class="pointer-events-none absolute top-0 left-0 w-full h-full bg-cover bg-center bg-no-repeat"
				style="background-image: url({backgroundImage})"
			/>
			<div
				class="pointer-events-none absolute top-0 left-0 w-full h-full bg-linear-to-t from-white to-white/85 dark:from-gray-900 dark:to-gray-900/90 z-0"
			></div>
		{/if}

		<div class="relative w-full h-full min-h-0 flex">
			<div
				class="h-full flex relative max-w-full min-w-0 min-h-0 flex-1 flex-col col-start-1 row-start-2"
				class:hidden={fullWidthTabs && !mainChatActive}
				style={fullWidthTabs ? mainChatStyle : undefined}
				data-main-chat-pane
				data-panel-group={fullWidthTabs ? mainChatGroupId : undefined}
				on:focusin={() => fullWidthTabs && terminalTabs?.focusMainChat()}
				on:pointerdown={() => fullWidthTabs && terminalTabs?.focusMainChat()}
				id={fullWidthTabs ? 'chat-panel-main-chat-view' : undefined}
				role={fullWidthTabs ? 'tabpanel' : undefined}
				aria-labelledby={fullWidthTabs ? 'chat-panel-main-chat' : undefined}
			>
				{#if loading}
					<div class="flex items-center justify-center h-full w-full">
						{#if embedded || !fullWidthTabs}
							<Spinner className="size-5" />
						{/if}
					</div>
				{:else}
					<FilesOverlay show={dragged} />
					{#if embedded}
						<div
							class="h-8 shrink-0 flex items-center justify-between gap-2 border-b border-gray-50/80 px-3 pb-1 text-gray-700 dark:border-gray-850/40 dark:text-gray-200"
						>
							<div class="flex min-w-0 items-center gap-2">
								<EmbeddedChatHistoryDropdown
									title={embeddedHeaderTitle}
									chats={embeddedChats}
									canCreateNew={!!onNewEmbeddedChat &&
										Object.keys(history?.messages ?? {}).length > 0}
									{loading}
									onNewChat={onNewEmbeddedChat}
									onSelectChat={onSelectEmbeddedChat}
									onDeleteChat={onDeleteEmbeddedChat}
								/>
							</div>
							{#if onCloseEmbedded}<Tooltip content={$i18n.t('Close')} placement="bottom">
									<button
										type="button"
										class="rounded-md py-1 text-gray-500 transition hover:text-gray-900 dark:hover:text-white px-0"
										on:click={() => onCloseEmbedded?.()}
										aria-label={$i18n.t('Close')}
									>
										<XMark className="size-4" strokeWidth="2" />
									</button>
								</Tooltip>{/if}
						</div>
					{:else}
						<Navbar
							tabbed={fullWidthTabs}
							bind:tabTitleEditor
							bind:tabActions
							bind:tabBarActions
							{liveParticipants}
							bind:this={navbarElement}
							readOnly={isShared}
							chat={{
								id: $chatId,
								archived: chat?.archived ?? false,
								folder_id: chat?.folder_id,
								meta: chat?.meta ?? {},
								chat: {
									title: $chatTitle,
									models: selectedModels,
									system: $settings.system ?? undefined,
									params: params,
									history: history,
									timestamp: Date.now()
								}
							}}
							{history}
							title={$chatTitle}
							shareEnabled={!!history.currentId}
							{initNewChat}
							scrollToTop={!isNearTop ? scrollToTop : null}
							{archiveChatHandler}
							{deleteChatHandler}
							{moveChatHandler}
							onSaveTempChat={async () => {
								try {
									if (!history?.currentId || !Object.keys(history.messages).length) {
										toast.error($i18n.t('No conversation to save'));
										return;
									}
									const messages = createMessagesList(history, history.currentId);
									const title =
										messages.find((m) => m.role === 'user')?.content ?? $i18n.t('New Chat');

									const savedChat = await createNewChat(
										localStorage.token,
										{
											id: uuidv4(),
											title: title.length > 50 ? `${title.slice(0, 50)}...` : title,
											models: selectedModels,
											params: params,
											history: history,
											messages: messages,
											timestamp: Date.now()
										},
										null,
										chatVariables
									);

									if (savedChat) {
										temporaryChatEnabled.set(false);
										chatId.set(savedChat.id);
										await refreshChatList(localStorage.token);

										await goto(`/c/${savedChat.id}`);
										toast.success($i18n.t('Conversation saved successfully'));
									}
								} catch (error) {
									console.error('Failed to save temporary chat:', error);
									toast.error($i18n.t('Failed to save conversation'));
								}
							}}
						/>
					{/if}
					<div id="chat-pane" class="flex flex-col flex-auto z-10 w-full @container overflow-auto">
						<div class="sr-only" aria-live="polite" aria-atomic="true">{liveStatus}</div>
						{#if ($settings?.landingPageMode === 'chat' && !$selectedFolder) || Boolean(history?.currentId && history?.messages?.[history.currentId])}
							<div
								class=" pb-2.5 flex flex-col justify-between w-full flex-auto overflow-auto h-0 max-w-full z-10 scrollbar-hidden"
								id="messages-container"
								bind:this={messagesContainerElement}
								on:scroll={(e) => {
									if (!messagesContainerElement) return;
									const { scrollTop, scrollHeight, clientHeight } = messagesContainerElement;
									// Content growing below the viewport must not stop following.
									autoScroll =
										scrollHeight - scrollTop <= clientHeight + 5 ||
										(autoScroll && scrollTop >= lastScrollTop);
									lastScrollTop = scrollTop;
									isNearTop = scrollTop <= 100;
								}}
							>
								<div class=" h-full w-full flex flex-col">
									<Messages
										bind:this={messagesRef}
										chatId={$chatId}
										user={chatOwner ?? (chat ? { id: chat.user_id } : $user)}
										readOnly={isShared}
										shareMode={chat?.chat?.share_mode ?? null}
										bind:history
										bind:treeIndex
										bind:windowMeta
										checkpoints={activeCheckpoints}
										onLoadOlderWindow={loadOlderWindow}
										onEnsureBranchLoaded={ensureBranchLoaded}
										{ensureMessageDetails}
										bind:autoScroll
										bind:prompt
										setInputText={(text) => {
											messageInput?.setTextHandler(text);
										}}
										bind:selectedModels
										{atSelectedModel}
										className={embedded || fullWidthTabs ? 'h-full flex pt-4' : 'h-full flex pt-18'}
										{sendMessage}
										{showMessage}
										{submitMessage}
										{continueResponse}
										{regenerateResponse}
										{mergeResponses}
										{chatActionHandler}
										{addMessages}
										{onToolCallResolved}
										allowDelete={!(generating || taskIds?.length)}
										forkHandler={$temporaryChatEnabled || isChannel ? null : handleForkChat}
										topPadding={!embedded && !fullWidthTabs}
										bottomPadding={files.length > 0}
										{onSelect}
										{onInsertToNote}
									/>
								</div>
							</div>

							{#if isShared && chat?.chat?.share_mode !== 'continue'}
								{#if canClone}
									<div
										class="pointer-events-none absolute inset-x-0 bottom-0 z-10 flex justify-center gap-2 bg-linear-to-t from-white dark:from-gray-900 to-transparent pb-5 pt-10"
									>
										<button
											class="flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-60 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white pointer-events-auto"
											disabled={cloning}
											on:click={cloneSharedChat}
										>
											{$i18n.t('Clone Chat')}
										</button>
									</div>
								{/if}
							{:else}
								<div
									id={embedded ? messageInputDropzoneId : undefined}
									class=" pb-[max(0.5rem,env(safe-area-inset-bottom))] {dragged ? 'z-0' : 'z-10'}"
								>
									{#if isChannel && $chatId}
										<EchoPartnerWhisperBar chatId={$chatId} />
									{/if}
									<MessageInput
										terminalSelectionEnabled={false}
										bind:terminalContext
										{typingUsers}
										on:typing={(event) => emitTyping(event.detail)}
										callActive={!!(bridge?.connected || bridge?.connecting)}
										callEnabled={!isShared && !isChannel}
										bind:this={messageInput}
										{history}
										{taskIds}
										bind:selectedModels
										onModelSelect={saveControls}
										bind:chatFiles
										bind:params
										onParamChange={saveParam}
										bind:files
										bind:prompt
										bind:autoScroll
										bind:selectedToolIds
										bind:selectedFilterIds
										bind:imageGenerationEnabled
										bind:codeInterpreterEnabled
										{pendingOAuthTools}
										{oauthRedirectHandler}
										bind:webSearchEnabled
										bind:atSelectedModel
										bind:showCommands
										bind:dragged
										dropzoneId={messageInputDropzoneId}
										chatId={$chatId}
										{embedded}
										forkHandler={$temporaryChatEnabled || isChannel ? null : handleForkChat}
										compactHandler={$temporaryChatEnabled || isChannel ? null : handleCompactChat}
										compactBusy={compacting}
										{toolApprovalMode}
										onToolApprovalModeChange={handleToolApprovalModeChange}
										{generating}
										{stopResponse}
										{createMessagePair}
										{onUpload}
										{onUpdate}
										messageQueue={$chatRequestQueues[$chatId] ?? []}
										{chatTasks}
										askUser={savedAskUserPrompt ?? socketAskUserPrompt}
										onQueueSendNow={sendQueuedMessageNow}
										onQueueEdit={editQueuedMessage}
										onQueueDelete={deleteQueuedMessage}
										onChange={(data: any) => {
											if (!loading && !$temporaryChatEnabled) {
												saveDraft(data, getDraftChatId());
											}
										}}
										onWebSearchToggle={handleWebSearchToggle}
										on:chatVariables={() => {
											showChatVariablesModal = true;
										}}
										on:submit={async (e) => {
											clearDraft(getDraftChatId());
											if (e.detail || files.length > 0) {
												await tick();

												submitHandler(withSelectedText(e.detail));
											}
										}}
									/>

									<div
										class="absolute bottom-1 text-xs text-gray-500 text-center line-clamp-1 right-0 left-0"
									>
										<!-- {$i18n.t('LLMs can make mistakes. Verify important information.')} -->
									</div>
								</div>
							{/if}
						{:else if embedded}
							<div class="flex h-full min-h-0 flex-col justify-end">
								{#if suggestedPrompts.length > 0}
									<div class="flex flex-1 items-end px-5 pb-8">
										<div class="w-full">
											<div class="mb-2 text-[0.75rem] text-gray-300 dark:text-gray-700">
												{$i18n.t('Suggested prompts')}
											</div>
											<div class="flex flex-col">
												{#each suggestedPrompts as suggestion}
													<button
														type="button"
														class="flex min-h-8 w-full items-center justify-between py-1 text-left text-[0.8125rem] leading-5 text-gray-500 transition hover:text-gray-700 dark:text-gray-500 dark:hover:text-gray-300"
														on:click={async () => {
															await tick();
															await submitHandler(withSelectedText(suggestion));
														}}
													>
														<span class="min-w-0 truncate">{suggestion}</span>
													</button>
												{/each}
											</div>
										</div>
									</div>
								{/if}
								<div id={embedded ? messageInputDropzoneId : undefined} class="pb-[max(0.5rem,env(safe-area-inset-bottom))] z-10">
									{#if isChannel && $chatId}
										<EchoPartnerWhisperBar chatId={$chatId} />
									{/if}
									<MessageInput
										terminalSelectionEnabled={false}
										bind:terminalContext
										{typingUsers}
										on:typing={(event) => emitTyping(event.detail)}
										callActive={!!(bridge?.connected || bridge?.connecting)}
										callEnabled={!isShared && !isChannel}
										bind:this={messageInput}
										{history}
										{taskIds}
										bind:selectedModels
										onModelSelect={saveControls}
										bind:chatFiles
										bind:params
										onParamChange={saveParam}
										bind:files
										bind:prompt
										bind:autoScroll
										bind:selectedToolIds
										bind:selectedFilterIds
										bind:imageGenerationEnabled
										bind:codeInterpreterEnabled
										{pendingOAuthTools}
										{oauthRedirectHandler}
										bind:webSearchEnabled
										bind:atSelectedModel
										bind:showCommands
										bind:dragged
										dropzoneId={messageInputDropzoneId}
										chatId={$chatId}
										{embedded}
										forkHandler={$temporaryChatEnabled || isChannel ? null : handleForkChat}
										compactHandler={$temporaryChatEnabled || isChannel ? null : handleCompactChat}
										compactBusy={compacting}
										{toolApprovalMode}
										onToolApprovalModeChange={handleToolApprovalModeChange}
										{generating}
										{stopResponse}
										{createMessagePair}
										{onUpload}
										{onUpdate}
										messageQueue={$chatRequestQueues[$chatId] ?? []}
										{chatTasks}
										askUser={savedAskUserPrompt ?? socketAskUserPrompt}
										onQueueSendNow={sendQueuedMessageNow}
										onQueueEdit={editQueuedMessage}
										onQueueDelete={deleteQueuedMessage}
										onChange={(data: any) => {
											if (!loading && !$temporaryChatEnabled) {
												saveDraft(data, getDraftChatId());
											}
										}}
										onWebSearchToggle={handleWebSearchToggle}
										on:chatVariables={() => {
											showChatVariablesModal = true;
										}}
										on:submit={async (e) => {
											clearDraft(getDraftChatId());
											if (e.detail || files.length > 0) {
												await tick();
												submitHandler(withSelectedText(e.detail));
											}
										}}
									/>
								</div>
							</div>
						{:else}
							<div class="flex min-h-full py-4">
								<Placeholder
									chatId={$chatId}
									bind:terminalContext
									callActive={!!(bridge?.connected || bridge?.connecting)}
									callEnabled={!isShared}
									bind:selectedModelIdx
									{history}
									bind:selectedModels
									onModelSelect={saveControls}
									bind:chatFiles
									bind:params
									onParamChange={saveParam}
									bind:messageInput
									bind:files
									bind:prompt
									bind:autoScroll
									bind:selectedToolIds
									bind:selectedFilterIds
									bind:imageGenerationEnabled
									bind:codeInterpreterEnabled
									bind:webSearchEnabled
									bind:atSelectedModel
									bind:showCommands
									bind:dragged
									{toolApprovalMode}
									onToolApprovalModeChange={handleToolApprovalModeChange}
									{pendingOAuthTools}
									{oauthRedirectHandler}
									{stopResponse}
									{createMessagePair}
									{onSelect}
									{onUpload}
									{onUpdate}
									messageQueue={$chatRequestQueues[$chatId] ?? []}
									askUser={savedAskUserPrompt ?? socketAskUserPrompt}
									onQueueSendNow={sendQueuedMessageNow}
									onQueueEdit={editQueuedMessage}
									onQueueDelete={deleteQueuedMessage}
									onWebSearchToggle={handleWebSearchToggle}
									on:chatVariables={() => {
										showChatVariablesModal = true;
									}}
									onChange={(data: any) => {
										if (!loading && !$temporaryChatEnabled) {
											saveDraft(data, getDraftChatId());
										}
									}}
									on:submit={async (e) => {
										clearDraft(getDraftChatId());
										if (e.detail || files.length > 0) {
											await tick();
											submitHandler(withSelectedText(e.detail));
										}
									}}
								/>
							</div>
						{/if}
					</div>
				{/if}

				{#if browserInteraction?.data?.tool_call}
					{#key browserInteraction.id}
						{@const interaction = browserInteraction}
						<EventConfirmDialog
							show={true}
							scopedToContainer={true}
							closeOnOutsideClick={false}
							title={$i18n.t('Tool Permissions')}
							confirmLabel={$i18n.t('Allow')}
							cancelLabel={$i18n.t('Deny')}
							timeoutMs={typeof interaction.data?.timeout_ms === 'number' &&
							interaction.data.timeout_ms > 0
								? interaction.data.timeout_ms
								: null}
							on:confirm={() => resolveBrowserInteraction(interaction, true)}
							on:cancel={() => resolveBrowserInteraction(interaction, false)}
						>
							<div class="text-sm text-gray-500">
								<div class="font-medium break-all">{interaction.data.tool_call.name}</div>
								<pre class="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-all">{JSON.stringify(
										interaction.data.tool_call.arguments,
										null,
										2
									)}</pre>
							</div>
						</EventConfirmDialog>
					{/key}
				{/if}

				{#if browserInteraction?.type === 'confirmation' && !browserInteraction?.data?.tool_call}
					{#key browserInteraction.id}
						{@const interaction = browserInteraction}
						<EventConfirmDialog
							show={true}
							scopedToContainer={true}
							closeOnOutsideClick={false}
							title={interaction.data?.title ?? ''}
							message={interaction.data?.message ?? ''}
							input={false}
							timeoutMs={typeof interaction.data?.timeout_ms === 'number' &&
							interaction.data.timeout_ms > 0
								? interaction.data.timeout_ms
								: null}
							on:confirm={(e) =>
								resolveBrowserInteraction(interaction, e.detail ? e.detail : true)}
							on:cancel={() => resolveBrowserInteraction(interaction, false)}
						/>
					{/key}
				{/if}

				{#if browserInteraction?.type === 'input'}
					{#key browserInteraction.id}
						{@const interaction = browserInteraction}
						<EventConfirmDialog
							show={true}
							scopedToContainer={true}
							closeOnOutsideClick={false}
							title={interaction.data?.title ?? ''}
							message={interaction.data?.message ?? ''}
							input={true}
							inputPlaceholder={interaction.data?.placeholder ?? ''}
							inputValue={interaction.data?.value ?? ''}
							inputType={interaction.data?.input?.type ?? interaction.data?.type ?? ''}
							inputOptions={interaction.data?.input?.options ?? interaction.data?.options ?? []}
							timeoutMs={typeof interaction.data?.timeout_ms === 'number' &&
							interaction.data.timeout_ms > 0
								? interaction.data.timeout_ms
								: null}
							on:confirm={(e) => resolveBrowserInteraction(interaction, e.detail)}
							on:cancel={() => resolveBrowserInteraction(interaction, null)}
						/>
					{/key}
				{/if}
			</div>

			{#if !embedded}
				<ChatTabs
					chatLoading={loading}
					bind:fullWidth={fullWidthTabs}
					bind:mainChatActive
					bind:mainChatStyle
					bind:mainChatGroupId
					title={$chatTitle || $i18n.t('New Chat')}
					tabTitleEditor={loading ? undefined : tabTitleEditor}
					tabActions={loading ? undefined : tabActions}
					tabBarActions={loading ? undefined : tabBarActions}
					bind:terminalContext
					bind:history
					bind:files
					chatId={$chatId}
					bind:this={terminalTabs}
					chatUser={chatOwner}
					modelId={selectedModelIds?.at(0) ?? null}
					submitPrompt={submitHandler}
					onAskFile={askFile}
					{stopResponse}
					{bridge}
					bind:callMode
					{showMessage}
					{eventTarget}
				/>
			{/if}
		</div>
	</div>
</div>

<style>
	:global(:where(html:not(.native-scrollbars))) ::-webkit-scrollbar {
		height: 0.5rem;
		width: 0.5rem;
	}
</style>
