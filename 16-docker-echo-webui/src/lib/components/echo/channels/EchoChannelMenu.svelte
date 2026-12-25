<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';

	const saveAs = (blob: Blob, filename: string): void => {
		const url = URL.createObjectURL(blob);
		const a = document.createElement('a');
		a.href = url;
		a.download = filename;
		a.style.display = 'none';
		document.body.appendChild(a);
		a.click();
		document.body.removeChild(a);
		setTimeout(() => URL.revokeObjectURL(url), 1000);
	};

	import Dropdown from '$lib/components/common/Dropdown.svelte';
	import DropdownMenu from '$lib/components/common/DropdownMenu.svelte';
	import DropdownSub from '$lib/components/common/DropdownSub.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import ConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';

	import { getChatById } from '$lib/apis/chats';
	import { getEchoToken } from '$lib/apis/echo';
	import {
		deleteEchoChannel,
		leaveEchoChannel,
		type EchoChannelSummary
	} from '$lib/apis/echo/channels';
	import { config, showOverview, user } from '$lib/stores';
	import { refreshEchoChannels } from '$lib/stores/echo';
	import { copyToClipboard, createMessagesList } from '$lib/utils';
	import { getOutputText } from '$lib/components/chat/Messages/structuredOutput';

	import AutomationModal from '$lib/components/AutomationModal.svelte';
	import DownloadIcon from '$lib/components/layout/Sidebar/icons/Download.svelte';
	import ClipboardIcon from '$lib/components/icons/Clipboard.svelte';
	import EditPencilIcon from '$lib/components/layout/Sidebar/icons/EditPencil.svelte';
	import MapIcon from '$lib/components/icons/Map.svelte';
	import TrashIcon from '$lib/components/layout/Sidebar/icons/Trash.svelte';
	import HashtagIcon from '$lib/components/icons/Hashtag.svelte';
	import { copyChatId, isPersistableChatId } from '$lib/utils/echo/chatId';

	const i18n: Writable<i18nType> = getContext('i18n');

	export let channel: EchoChannelSummary;
	export let isMaster: boolean = false;
	export let onRename: (() => void) | null = null;
	export let onDeleted: ((channelId: string) => void) | null = null;
	export let onLeft: ((channelId: string) => void) | null = null;
	export let onOpenChange: ((open: boolean) => void) | null = null;
	export let scrollToTop: (() => void) | null = null;
	export let hasMessages: boolean = false;
	export let align: 'start' | 'end' = 'start';
	export let sideOffset: number = 4;

	let show = false;
	let showLeaveConfirm = false;
	let showDeleteConfirm = false;
	let showAutomationModal = false;
	let busyAction = false;

	$: canScheduleAutomation =
		isMaster &&
		Boolean(($config?.features as any)?.enable_automations) &&
		($user?.role === 'admin' || ($user?.permissions?.features?.automations ?? false));

	interface ChannelMessageLike {
		role?: string;
		content?: string;
		output?: unknown;
		user_name?: string;
		author_name?: string;
		modelName?: string;
		model?: string;
		timestamp?: number;
	}

	interface ChannelChatPayload {
		id?: string;
		title?: string;
		chat?: {
			title?: string;
			history?: {
				messages?: Record<string, ChannelMessageLike>;
				currentId?: string | null;
			};
			messages?: ChannelMessageLike[];
		};
	}

	const sanitizeFileName = (raw: string): string => {
		const cleaned = (raw || 'canal').trim().replace(/[\\/:*?"<>|]+/g, '_');
		return cleaned || 'canal';
	};

	const escapeHtml = (value: string): string =>
		value
			.replace(/&/g, '&amp;')
			.replace(/</g, '&lt;')
			.replace(/>/g, '&gt;')
			.replace(/"/g, '&quot;')
			.replace(/'/g, '&#39;');

	const extractOrderedMessages = (chatData: ChannelChatPayload): ChannelMessageLike[] => {
		const history = chatData?.chat?.history;
		if (history && history.messages && history.currentId) {
			const list = createMessagesList(history, history.currentId) as ChannelMessageLike[];
			if (Array.isArray(list) && list.length > 0) {
				return list;
			}
		}
		if (Array.isArray(chatData?.chat?.messages)) {
			return chatData.chat.messages;
		}
		return [];
	};

	const formatMessageAuthor = (message: ChannelMessageLike): string => {
		if (message.author_name && message.author_name.trim()) {
			return message.author_name.trim();
		}
		if (message.user_name && message.user_name.trim()) {
			return message.user_name.trim();
		}
		if (message.role === 'assistant') {
			return message.modelName || message.model || 'ÉCHO';
		}
		return (message.role || 'USER').toUpperCase();
	};

	const formatMessageBody = (message: ChannelMessageLike): string => {
		const out = getOutputText(message.output as any);
		if (out && out.trim()) return out;
		return typeof message.content === 'string' ? message.content : '';
	};

	const getChannelAsText = (chatData: ChannelChatPayload): string => {
		const messages = extractOrderedMessages(chatData);
		const chatText = messages.reduce((acc, message) => {
			const author = formatMessageAuthor(message);
			const content = formatMessageBody(message);
			return `${acc}### ${author}\n${content}\n\n`;
		}, '');
		return chatText.trim();
	};

	const fetchChannelChat = async (): Promise<ChannelChatPayload | null> => {
		const token = typeof localStorage !== 'undefined' ? (localStorage.token ?? '') : '';
		try {
			const data = (await getChatById(token, channel.channel_id)) as ChannelChatPayload | null;
			if (!data) {
				toast.error($i18n.t('echo.channels.load_content_error'));
				return null;
			}
			return data;
		} catch (error) {
			toast.error(`${error}`);
			return null;
		}
	};

	const downloadJSONExport = async () => {
		const chatData = await fetchChannelChat();
		if (!chatData) return;

		const blob = new Blob([JSON.stringify([chatData], null, 2)], {
			type: 'application/json'
		});
		saveAs(blob, `channel-${sanitizeFileName(channel.title)}-${Date.now()}.json`);
	};

	const downloadTxt = async () => {
		const chatData = await fetchChannelChat();
		if (!chatData) return;

		const chatText = getChannelAsText(chatData);
		const blob = new Blob([chatText], {
			type: 'text/plain;charset=utf-8'
		});
		saveAs(blob, `channel-${sanitizeFileName(channel.title)}.txt`);
	};

	const downloadPdf = async () => {
		const chatData = await fetchChannelChat();
		if (!chatData) return;

		try {
			const { default: jsPDF } = await import('jspdf');
			const chatText = getChannelAsText(chatData);
			const doc = new jsPDF('p', 'mm', 'a4');

			const left = 15;
			const top = 20;
			const right = 15;
			const bottom = 20;
			const pageWidth = doc.internal.pageSize.getWidth();
			const pageHeight = doc.internal.pageSize.getHeight();
			const usableWidth = pageWidth - left - right;

			let y = top;

			doc.setFontSize(13);
			const titleLines = doc.splitTextToSize(`# ${channel.title}`, usableWidth) as string[];
			for (const line of titleLines) {
				doc.text(line, left, y);
				y += 6;
			}
			y += 3;

			const fontSize = 9;
			doc.setFontSize(fontSize);
			const lineHeight = 4.5;

			const paragraphs = (chatText || $i18n.t('echo.channels.pdf_no_messages')).split('\n');
			for (const paragraph of paragraphs) {
				const lines = doc.splitTextToSize(paragraph || ' ', usableWidth) as string[];
				for (const line of lines) {
					if (y + lineHeight > pageHeight - bottom) {
						doc.addPage();
						y = top;
					}
					doc.text(line, left, y);
					y += lineHeight;
				}
				y += 1;
			}

			doc.save(`channel-${sanitizeFileName(channel.title)}.pdf`);
		} catch (error) {
			console.error('Error generating channel PDF', error);
			toast.error($i18n.t('echo.channels.pdf_generate_error'));
		}
	};

	const copyChannelText = async () => {
		const chatData = await fetchChannelChat();
		if (!chatData) return;

		const chatText = getChannelAsText(chatData);
		const ok = await copyToClipboard(chatText);
		if (ok) {
			toast.success($i18n.t('Copied to clipboard'));
		} else {
			toast.error($i18n.t('echo.channels.clipboard_copy_error'));
		}
	};

	const printChannel = async () => {
		const chatData = await fetchChannelChat();
		if (!chatData) return;

		const messages = extractOrderedMessages(chatData);
		const titleEscaped = escapeHtml(channel.title || $i18n.t('echo.channels.channel_default_title'));
		const renderedMessages = messages
			.map((msg) => {
				const author = escapeHtml(formatMessageAuthor(msg));
				const body = escapeHtml(formatMessageBody(msg));
				const ts =
					typeof msg.timestamp === 'number' && msg.timestamp > 0
						? new Date(msg.timestamp * (msg.timestamp < 1e12 ? 1000 : 1)).toLocaleString(
								$i18n.language || undefined
							)
						: '';
				return `<article class="msg"><header><strong>${author}</strong>${ts ? `<span>${escapeHtml(ts)}</span>` : ''}</header><pre>${body}</pre></article>`;
			})
			.join('');

		const html = `<!doctype html>
<html lang="${$i18n.language || 'en'}">
<head>
<meta charset="utf-8" />
<title># ${titleEscaped}</title>
<style>
	body { font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; color: #111827; background: #ffffff; margin: 24px; line-height: 1.5; }
	h1 { font-size: 20px; margin: 0 0 16px; border-bottom: 1px solid #e5e7eb; padding-bottom: 8px; }
	.msg { margin-bottom: 14px; padding: 10px 12px; border: 1px solid #e5e7eb; border-radius: 8px; page-break-inside: avoid; }
	.msg header { display: flex; justify-content: space-between; gap: 12px; font-size: 12px; color: #374151; margin-bottom: 6px; }
	.msg pre { margin: 0; white-space: pre-wrap; word-wrap: break-word; font-family: inherit; font-size: 13px; color: #111827; }
	.empty { color: #6b7280; font-style: italic; }
</style>
</head>
<body>
	<h1># ${titleEscaped}</h1>
	${renderedMessages || `<p class="empty">${escapeHtml($i18n.t('echo.channels.print_no_messages'))}</p>`}
</body>
</html>`;

		const iframe = document.createElement('iframe');
		iframe.style.position = 'fixed';
		iframe.style.right = '0';
		iframe.style.bottom = '0';
		iframe.style.width = '0';
		iframe.style.height = '0';
		iframe.style.border = '0';
		iframe.setAttribute('aria-hidden', 'true');
		document.body.appendChild(iframe);

		let cleaned = false;
		const cleanup = () => {
			if (cleaned) return;
			cleaned = true;
			if (iframe.parentNode) {
				iframe.parentNode.removeChild(iframe);
			}
		};

		try {
			const doc = iframe.contentDocument || iframe.contentWindow?.document;
			if (!doc) {
				cleanup();
				toast.error($i18n.t('echo.channels.print_prepare_error'));
				return;
			}
			doc.open();
			doc.write(html);
			doc.close();

			const win = iframe.contentWindow;
			if (!win) {
				cleanup();
				toast.error($i18n.t('echo.channels.print_launch_error'));
				return;
			}

			win.onafterprint = cleanup;
			setTimeout(() => {
				try {
					win.focus();
					win.print();
				} catch (err) {
					console.error('Print error', err);
					toast.error($i18n.t('echo.channels.print_launch_error'));
					cleanup();
				}
			}, 100);
			setTimeout(cleanup, 60_000);
		} catch (error) {
			cleanup();
			toast.error(`${error}`);
		}
	};

	const confirmLeaveHandler = async () => {
		if (busyAction) return;
		busyAction = true;
		try {
			await leaveEchoChannel(getEchoToken(), channel.channel_id);
			await refreshEchoChannels();
			toast.success($i18n.t('echo.channels.left_success'));
			onLeft?.(channel.channel_id);
		} catch (error) {
			toast.error(`${error}`);
		} finally {
			busyAction = false;
		}
	};

	const confirmDeleteHandler = async () => {
		if (busyAction) return;
		busyAction = true;
		try {
			await deleteEchoChannel(getEchoToken(), channel.channel_id);
			await refreshEchoChannels();
			toast.success($i18n.t('echo.channels.deleted_success'));
			onDeleted?.(channel.channel_id);
		} catch (error) {
			toast.error(`${error}`);
		} finally {
			busyAction = false;
		}
	};
</script>

<Dropdown
	{align}
	{sideOffset}
	closeOnSelect
	bind:show
	onOpenChange={(state) => {
		onOpenChange?.(state);
	}}
>
	<Tooltip content={$i18n.t('More')}>
		<slot />
	</Tooltip>

	<div slot="content">
		<DropdownMenu className="select-none min-w-[12.5rem] transition">
			{#if scrollToTop}
				<button
					type="button"
					role="menuitem"
					draggable="false"
					class="flex h-[1.6875rem] gap-2 items-center rounded-xl px-2 text-[0.8125rem] cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-900 w-full"
					on:click={() => {
						show = false;
						scrollToTop?.();
					}}
				>
					<svg
						xmlns="http://www.w3.org/2000/svg"
						fill="none"
						viewBox="0 0 24 24"
						stroke-width="1.5"
						stroke="currentColor"
						class="size-3.5 shrink-0"
						aria-hidden="true"
					>
						<path
							stroke-linecap="round"
							stroke-linejoin="round"
							d="M4.5 10.5 12 3m0 0 7.5 7.5M12 3v18"
						/>
					</svg>
					<div class="flex items-center whitespace-nowrap text-left">{$i18n.t('Scroll to Top')}</div>
				</button>
			{/if}

			{#if hasMessages}
				<button
					type="button"
					role="menuitem"
					draggable="false"
					class="flex h-[1.6875rem] gap-2 items-center rounded-xl px-2 text-[0.8125rem] cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-900 w-full"
					aria-haspopup="dialog"
					on:click={() => {
						show = false;
						showOverview.set(true);
					}}
				>
					<MapIcon className="size-3.5 shrink-0" strokeWidth="1.5" />
					<div class="flex items-center whitespace-nowrap text-left">{$i18n.t('Overview')}</div>
				</button>
			{/if}

			{#if scrollToTop || hasMessages}
				<hr class="border-gray-50/30 dark:border-gray-800/30 mx-1 my-0.5" />
			{/if}

			{#if canScheduleAutomation}
				<button
					type="button"
					role="menuitem"
					draggable="false"
					class="flex h-[1.6875rem] gap-2 items-center rounded-xl px-2 text-[0.8125rem] cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-900 w-full"
					on:click={() => {
						show = false;
						showAutomationModal = true;
					}}
				>
					<svg
						class="size-3.5 shrink-0"
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="1.5"
						stroke-linecap="round"
						stroke-linejoin="round"
						aria-hidden="true"
					>
						<circle cx="12" cy="12" r="10" />
						<polyline points="12 6 12 12 16 14" />
					</svg>
					<div class="flex items-center whitespace-nowrap text-left">{$i18n.t('Schedule automation')}</div>
				</button>
			{/if}

			<DropdownSub contentClass="select-none z-50">
				<button
					type="button"
					role="menuitem"
					slot="trigger"
					draggable="false"
					class="flex h-[1.6875rem] gap-2 items-center rounded-xl px-2 text-[0.8125rem] cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-900 w-full"
				>
					<DownloadIcon className="size-3.5" strokeWidth="1.5" />
					<div class="flex items-center">{$i18n.t('Download')}</div>
				</button>

				<button
					type="button"
					role="menuitem"
					draggable="false"
					class="flex h-[1.6875rem] gap-2 items-center rounded-xl px-2 text-[0.8125rem] cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-900 w-full"
					on:click={() => {
						void downloadJSONExport();
					}}
				>
					<div class="flex items-center line-clamp-1">{$i18n.t('Export chat (.json)')}</div>
				</button>

				<button
					type="button"
					role="menuitem"
					draggable="false"
					class="flex h-[1.6875rem] gap-2 items-center rounded-xl px-2 text-[0.8125rem] cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-900 w-full"
					on:click={() => {
						void downloadTxt();
					}}
				>
					<div class="flex items-center line-clamp-1">{$i18n.t('Plain text (.txt)')}</div>
				</button>

				<button
					type="button"
					role="menuitem"
					draggable="false"
					class="flex h-[1.6875rem] gap-2 items-center rounded-xl px-2 text-[0.8125rem] cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-900 select-none w-full"
					on:click={() => {
						void downloadPdf();
					}}
				>
					<div class="flex items-center line-clamp-1">{$i18n.t('PDF document (.pdf)')}</div>
				</button>
			</DropdownSub>

			<button
				type="button"
				role="menuitem"
				draggable="false"
				class="flex h-[1.6875rem] gap-2 items-center rounded-xl px-2 text-[0.8125rem] cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-900 w-full"
				on:click={() => {
					void copyChannelText();
				}}
			>
				<ClipboardIcon className="size-3.5" strokeWidth="1.5" />
				<div class="flex items-center">{$i18n.t('Copy')}</div>
			</button>

			<button
				type="button"
				role="menuitem"
				draggable="false"
				class="flex h-[1.6875rem] gap-2 items-center rounded-xl px-2 text-[0.8125rem] cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-900 w-full"
				on:click={() => {
					void printChannel();
				}}
			>
				<svg
					class="size-3.5 shrink-0"
					viewBox="0 0 24 24"
					fill="none"
					stroke="currentColor"
					stroke-width="1.5"
					stroke-linecap="round"
					stroke-linejoin="round"
					aria-hidden="true"
				>
					<polyline points="6 9 6 2 18 2 18 9" />
					<path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2" />
					<rect x="6" y="14" width="12" height="8" />
				</svg>
				<div class="flex items-center">{$i18n.t('echo.channels.print')}</div>
			</button>

			{#if isMaster}
				<button
					type="button"
					role="menuitem"
					draggable="false"
					class="flex h-[1.6875rem] gap-2 items-center rounded-xl px-2 text-[0.8125rem] cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-900 w-full"
					on:click={() => {
						show = false;
						onRename?.();
					}}
				>
					<EditPencilIcon className="size-3.5" strokeWidth="1.5" />
					<div class="flex items-center">{$i18n.t('Rename')}</div>
				</button>
			{/if}

			<hr class="border-gray-50/30 dark:border-gray-800/30 mx-1 my-0.5" />

			{#if !isMaster}
				<button
					type="button"
					role="menuitem"
					draggable="false"
					disabled={busyAction}
					class="flex h-[1.6875rem] gap-2 items-center rounded-xl px-2 text-[0.8125rem] cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-900 text-amber-700 dark:text-amber-400 w-full disabled:opacity-50"
					on:click={() => {
						show = false;
						showLeaveConfirm = true;
					}}
				>
					<svg
						class="size-3.5 shrink-0"
						viewBox="0 0 24 24"
						fill="none"
						stroke="currentColor"
						stroke-width="1.5"
						stroke-linecap="round"
						stroke-linejoin="round"
						aria-hidden="true"
					>
						<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
						<polyline points="16 17 21 12 16 7" />
						<line x1="21" y1="12" x2="9" y2="12" />
					</svg>
					<div class="flex items-center">{$i18n.t('echo.channels.leave_channel')}</div>
				</button>
			{:else}
				<button
					type="button"
					role="menuitem"
					draggable="false"
					disabled={busyAction}
					class="flex h-[1.6875rem] gap-2 items-center rounded-xl px-2 text-[0.8125rem] cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-900 text-red-600 dark:text-red-400 w-full disabled:opacity-50"
					on:click={() => {
						show = false;
						showDeleteConfirm = true;
					}}
				>
					<TrashIcon className="size-3.5" strokeWidth="1.5" />
					<div class="flex items-center">{$i18n.t('echo.channels.delete_channel')}</div>
				</button>
			{/if}

			{#if isPersistableChatId(channel?.channel_id)}
				<hr class="border-gray-50/30 dark:border-gray-800/30 mx-1 my-0.5" />

				<button
					type="button"
					role="menuitem"
					draggable="false"
					class="flex h-[1.6875rem] gap-2 items-center rounded-xl px-2 text-[0.8125rem] cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-900 w-full"
					on:click={() => {
						void copyChatId(channel.channel_id, (k, o) => $i18n.t(k, o));
					}}
				>
					<HashtagIcon className="size-3.5 shrink-0" strokeWidth="1.5" />
					<div class="flex items-center">{$i18n.t('echo.chat_menu.copy_id')}</div>
				</button>
			{/if}
		</DropdownMenu>
	</div>
</Dropdown>

<ConfirmDialog
	bind:show={showLeaveConfirm}
	title={$i18n.t('echo.channels.leave_confirm_title')}
	message={$i18n.t('echo.channels.leave_confirm_message', { title: channel.title })}
	confirmLabel={$i18n.t('echo.channels.leave_confirm_btn')}
	on:confirm={() => {
		void confirmLeaveHandler();
	}}
/>

<ConfirmDialog
	bind:show={showDeleteConfirm}
	title={$i18n.t('echo.channels.delete_confirm_title')}
	message={$i18n.t('echo.channels.delete_confirm_message', { title: channel.title })}
	confirmLabel={$i18n.t('echo.common.delete')}
	on:confirm={() => {
		void confirmDeleteHandler();
	}}
/>

{#if showAutomationModal}
	<AutomationModal
		bind:show={showAutomationModal}
		defaultTargetType="channel"
		defaultChannelId={channel.channel_id}
	/>
{/if}
