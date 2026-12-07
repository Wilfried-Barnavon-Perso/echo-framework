<script lang="ts">
	import { toast } from 'svelte-sonner';
	import { v4 as uuidv4 } from 'uuid';
	import Sortable from 'sortablejs';

	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import {
		user,
		chats,
		settings,
		chatId,
		chatTitle,
		tags,
		folders as _folders,
		showSidebar,
		showTabs,
		showSearch,
		mobile,
		pinnedChats,
		pinnedNotes,
		temporaryChatEnabled,
		socket,
		config,
		visiblePinnedModels,
		visibleControls,
		selectedFolder,
		WEBUI_NAME,
		sidebarWidth
	} from '$lib/stores';
	import {
		allLoaded,
		loadNextChatListPage,
		refreshChatList,
		refreshSidebar,
		registerFolderRefreshHandler,
		setAllChatsRead,
		setChatActive,
		setChatReadAt
	} from '$lib/stores/chatList';
	import { onMount, getContext, setContext, tick, onDestroy } from 'svelte';
	import { writable } from 'svelte/store';

	const i18n: any = getContext('i18n');
	// Preserve the former app sidebar label for i18n extraction.
	// t('App navigation')

	$: canImportChats = $user?.role === 'admin' || ($user?.permissions?.chat?.import ?? true);

	import {
		getAllTags,
		toggleChatPinnedStatusById,
		getChatById,
		updateChatById,
		updateChatFolderIdById,
		importChats,
		deleteAllChats,
		archiveChatById,
		deleteChatById,
		getChatListBySearchText,
		markChatsRead
	} from '$lib/apis/chats';
	import {
		createNewFolder,
		getFolders,
		getSharedFolders,
		updateFolderParentIdById
	} from '$lib/apis/folders';
	import { createNewNote, getPinnedNoteList, toggleNotePinnedStatusById } from '$lib/apis/notes';
	import { updateUserSettings } from '$lib/apis/users';
	import { createNoteHandler } from '$lib/components/notes/utils';
	import { WEBUI_API_BASE_URL, WEBUI_BASE_URL } from '$lib/constants';

	import InboxButton from './InboxButton.svelte';
	import InboxHost from './InboxHost.svelte';
	import InboxPanel from './InboxPanel.svelte';
	let inboxHost: InboxHost;
	let inboxPanel: InboxPanel;
	$: inboxOpened =
		$config?.features?.enable_notifications &&
		!!$page.state.inbox &&
		$page.state.inboxUserId === $user?.id;
	import InboxBadge from './InboxBadge.svelte';
	import { inboxCount } from '$lib/stores/inbox';
	import UserMenu from './Sidebar/UserMenu.svelte';
	import ChatItem from './Sidebar/ChatItem.svelte';
	import Spinner from '../common/Spinner.svelte';
	import Loader from '../common/Loader.svelte';
	import Folder from '../common/Folder.svelte';
	import SidebarSection from './Sidebar/Section.svelte';
	import Tooltip from '../common/Tooltip.svelte';
	import Folders from './Sidebar/Folders.svelte';
	import SharedFolderItem from './Sidebar/SharedFolderItem.svelte';
	import { respondEchoChannelInvite } from '$lib/apis/echo/channels';
	import {
		echoChannelsList,
		echoChannelInvites,
		refreshEchoChannels,
		clearEchoChannelUnread
	} from '$lib/stores/echo';
	import EchoCreateChannelModal from '$lib/components/echo/channels/EchoCreateChannelModal.svelte';
	import EchoChannelMenu from '$lib/components/echo/channels/EchoChannelMenu.svelte';
	import HashtagIcon from '../icons/Hashtag.svelte';
	import SearchModal from './SearchModal.svelte';
	import FolderModal from './Sidebar/Folders/FolderModal.svelte';
	import PinnedModelList from './Sidebar/PinnedModelList.svelte';
	import PinnedNoteList from './Sidebar/PinnedNoteList.svelte';
	import CalendarIcon from './Sidebar/icons/Calendar.svelte';
	import ClockIcon from './Sidebar/icons/Clock.svelte';
	import CodeIcon from './Sidebar/icons/Code.svelte';
	import EditPencilIcon from './Sidebar/icons/EditPencil.svelte';
	import NotesIcon from './Sidebar/icons/Notes.svelte';
	import SearchIcon from './Sidebar/icons/Search.svelte';
	import Sidebar from '../icons/Sidebar.svelte';
	import WorkspaceIcon from './Sidebar/icons/Workspace.svelte';
	import HotkeyHint from '../common/HotkeyHint.svelte';
	import Dropdown from '../common/Dropdown.svelte';
	import DropdownMenu from '../common/DropdownMenu.svelte';
	import CheckIcon from '../icons/Check.svelte';
	import ArchiveBoxIcon from '../icons/ArchiveBox.svelte';
	import GarbageBinIcon from '../icons/GarbageBin.svelte';
	import XMarkIcon from '../icons/XMark.svelte';
	import ConfirmDialog from '../common/ConfirmDialog.svelte';
	import MoreHorizontalIcon from './Sidebar/icons/MoreHorizontal.svelte';
	import MobileSwipePanel from '../common/MobileSwipePanel.svelte';

	// [ECHO-V6-HOOK] Épuration du menu latéral : seul Workspace reste épinglé par défaut
	const DEFAULT_PINNED_ITEMS = ['workspace'];

	let scrollTop = 0;

	let navElement: HTMLDivElement;
	let openSidebarButton: HTMLButtonElement;
	let closeSidebarButton: HTMLButtonElement;
	let shiftKey = false;

	let selectedChatId = null;
	const selectedChatIds = writable(new Set<string>());
	const selectionBusy = writable(false);
	let selectionAnchor: string | null = null;
	const chatSelection = {
		ids: selectedChatIds,
		busy: selectionBusy,
		setAnchor(id: string) {
			if (!$selectionBusy) selectionAnchor = id;
		},
		clear() {
			if ($selectionBusy) return;
			selectedChatIds.set(new Set());
			selectionAnchor = null;
		},
		select(id: string, shift = false) {
			if ($selectionBusy) return;
			const visible = [
				...new Set(
					Array.from(navElement?.querySelectorAll<HTMLElement>('[data-sidebar-chat-id]') ?? [])
						.filter(
							(element) =>
								element.getClientRects().length > 0 &&
								element.dataset.sidebarChatReadonly !== 'true'
						)
						.map((element) => element.dataset.sidebarChatId!)
				)
			];
			const index = visible.indexOf(id);
			if (index < 0) return;
			const next = new Set([...$selectedChatIds].filter((id) => visible.includes(id)));
			const remove = next.has(id);
			const start = selectionAnchor === null ? -1 : visible.indexOf(selectionAnchor);
			if (shift && !remove && start >= 0) {
				for (const id of visible.slice(Math.min(start, index), Math.max(start, index) + 1)) {
					next.add(id);
				}
			} else if (remove) {
				next.delete(id);
			} else {
				next.add(id);
			}
			if (!shift || start < 0) selectionAnchor = id;
			selectedChatIds.set(next);
		}
	};
	let showDeleteSelectedConfirm = false;
	let deleteSelectedIds: string[] = [];
	$: canDeleteChats = $user?.role === 'admin' || ($user?.permissions?.chat?.delete ?? true);
	setContext('sidebar-chat-selection', chatSelection);

	const applySelectedChatAction = async (action: 'archive' | 'delete', ids: string[]) => {
		if ($selectionBusy || ids.length === 0 || (action === 'delete' && !canDeleteChats)) return;
		selectionBusy.set(true);
		const succeeded = new Set<string>();
		try {
			for (const id of ids) {
				try {
					const result = await (action === 'archive' ? archiveChatById : deleteChatById)(
						localStorage.token,
						id
					);
					if (!result) throw new Error('Chat action failed');
					succeeded.add(id);
				} catch (error) {
					console.error(`Failed to ${action} chat:`, error);
				}
			}
			selectedChatIds.update(
				(selected) => new Set([...selected].filter((id) => !succeeded.has(id)))
			);
			if (succeeded.size > 0) {
				toast.success(
					$i18n.t(action === 'archive' ? '{{count}} chats archived.' : '{{count}} chats deleted.', {
						count: succeeded.size
					})
				);
				if (succeeded.has($chatId)) {
					await goto('/');
					chatId.set('');
				}
				await Promise.all([
					refreshSidebar(localStorage.token),
					...(action === 'delete'
						? [getAllTags(localStorage.token).then((value) => tags.set(value))]
						: [])
				]);
			}
		} catch (error) {
			toast.error(`${error}`);
		} finally {
			if (succeeded.size < ids.length) {
				toast.error(
					$i18n.t('Could not update {{count}} chats. They remain selected so you can try again.', {
						count: ids.length - succeeded.size
					})
				);
			}
			selectionBusy.set(false);
			if ($selectedChatIds.size === 0) chatSelection.clear();
		}
	};

	// Follow chatId changes on navigation; preserve the click's optimistic highlight until chatId catches up.
	$: selectedChatId = $chatId || null;

	let showCreateChannel = false;

	// Pagination variables
	let chatListLoading = false;
	let chatListReady = false;
	// Read pagination state when the shared list publishes its rows.
	$: allChatsLoaded = $chats !== null && allLoaded;

	let showCreateFolderModal = false;

	let showPinnedModels = true;
	let showPinnedNotes = false;
	let showChannels = false;
	let respondingChannelIds: Record<string, boolean> = {};
	let openChannelMenuId: string | null = null;
	let renamingChannelId: string | null = null;
	let renamingChannelTitle = '';
	let savingChannelRename = false;

	const startRenameChannel = async (channelId: string, currentTitle: string) => {
		renamingChannelId = channelId;
		renamingChannelTitle = currentTitle;
		await tick();
		setTimeout(() => {
			const input = document.getElementById(
				`echo-channel-title-input-${channelId}`
			) as HTMLInputElement | null;
			if (input) {
				input.focus();
				input.select();
			}
		}, 0);
	};

	const cancelRenameChannel = () => {
		if (savingChannelRename) return;
		renamingChannelId = null;
		renamingChannelTitle = '';
	};

	const submitRenameChannel = async (channelId: string, originalTitle: string) => {
		if (savingChannelRename) return;
		const trimmed = renamingChannelTitle.trim();
		if (!trimmed) {
			toast.error($i18n.t('Title cannot be an empty string.'));
			return;
		}
		if (trimmed === originalTitle) {
			renamingChannelId = null;
			renamingChannelTitle = '';
			return;
		}

		savingChannelRename = true;
		try {
			const res = await updateChatById(localStorage.token, channelId, { title: trimmed });
			if (res) {
				if ($chatId === channelId) {
					chatTitle.set(trimmed);
				}
				await refreshEchoChannels();
				toast.success($i18n.t('echo.sidebar.channel_renamed'));
			}
		} catch (error) {
			toast.error(`${error}`);
		} finally {
			savingChannelRename = false;
			renamingChannelId = null;
			renamingChannelTitle = '';
		}
	};

	const handleChannelRemoved = async (channelId: string) => {
		if ($chatId === channelId) {
			await goto('/');
			chatId.set('');
		}
	};
	$: pendingInvitesCount = $echoChannelInvites?.length ?? 0;
	// Visibilité de l'onglet : le curseur de lecture serveur n'avance que si l'onglet est visible.
	let tabVisible = typeof document === 'undefined' || document.visibilityState === 'visible';
	$: {
		const cur = $echoChannelsList.find((c) => c.channel_id === $chatId);
		if (tabVisible && cur && (cur.unread || cur.mention_unread)) void clearEchoChannelUnread(cur.channel_id);
	}
	$: if (pendingInvitesCount > 0) {
		showChannels = true;
	}
	let showFolders = false;
	let showSharedFolders = false;
	let showChatsMenu = false;

	let folders = {};
	type SelectedSidebarFolder = { id: string } | null;
	let folderRegistry: Record<
		string,
		{
			setFolderItems?: () => unknown;
			upsertChat?: (chat: Record<string, unknown>) => unknown;
			setChatActive?: (chatId: string, active: boolean, pendingApproval: boolean) => boolean;
			setChatReadAt?: (chatId: string, lastReadAt: number) => boolean;
			setAllChatsRead?: () => unknown;
		}
	> = {};

	let newFolderId = null;

	let sharedFolders: any[] = [];

	const initSelectedFolderChats = (folder: SelectedSidebarFolder) => {
		if (!folder?.id) {
			return;
		}

		folderRegistry[folder.id]?.setFolderItems?.();
	};

	$: pinnedItems = ($settings?.pinnedMenuItems ?? DEFAULT_PINNED_ITEMS).filter(
		(id) => id !== 'notes' && id !== 'playground'
	);

	$: isMenuItemVisible = (id) => {
		switch (id) {
			case 'notes':
				// [ECHO-V6-HOOK] Notes désactivées au profit du Codex et des Méta-Artéfacts
				return false;
			case 'workspace':
				// [ECHO-V6-HOOK] Workspace souverain ECHO accessible
				return true;
			case 'automations':
				return (
					$config?.features?.enable_automations &&
					($user?.role === 'admin' || $user?.permissions?.features?.automations)
				);
			case 'calendar':
				return (
					$config?.features?.enable_calendar &&
					($user?.role === 'admin' || $user?.permissions?.features?.calendar)
				);
			case 'playground':
				// [ECHO-V6-HOOK] Playground désactivé
				return false;
			default:
				return false;
		}
	};

	const getMenuItemMeta = (id) => {
		const items = {
			notes: { label: $i18n.t('Notes'), href: '/notes', iconType: 'note' },
			workspace: { label: $i18n.t('Workspace'), href: '/workspace', iconType: 'workspace' },
			automations: { label: $i18n.t('Automations'), href: '/automations', iconType: 'automations' },
			calendar: { label: $i18n.t('Calendar'), href: '/calendar', iconType: 'calendar' },
			playground: { label: $i18n.t('Playground'), href: '/playground', iconType: 'playground' }
		};
		return items[id];
	};

	const menuItemPathPrefixes = {
		notes: '/notes',
		workspace: '/workspace',
		calendar: '/calendar',
		automations: '/automations',
		playground: '/playground'
	};

	const getActiveMenuItemId = (pathname) => {
		for (const [id, pathPrefix] of Object.entries(menuItemPathPrefixes)) {
			if (pathname === pathPrefix || pathname.startsWith(`${pathPrefix}/`)) {
				return id;
			}
		}

		return null;
	};

	$: activeMenuItemId = getActiveMenuItemId($page.url.pathname);

	const initPinnedMenuSortable = () => {
		const el = document.getElementById('pinned-menu-items-list');
		if (el && !$mobile) {
			new Sortable(el, {
				animation: 150,
				onUpdate: async (event) => {
					const itemId = event.item.dataset.id;
					const newIndex = event.newIndex;
					const current = [...pinnedItems];
					const oldIndex = current.indexOf(itemId);
					current.splice(oldIndex, 1);
					current.splice(newIndex, 0, itemId);
					settings.set({ ...$settings, pinnedMenuItems: current });
					await updateUserSettings(localStorage.token, { ui: { pinnedMenuItems: current } });
				}
			});
		}
	};

	$: initSelectedFolderChats($selectedFolder as SelectedSidebarFolder);

	const initFolders = async () => {
		if ($config?.features?.enable_folders === false) {
			return;
		}

		const [folderList, sharedFolderList] = await Promise.all([
			getFolders(localStorage.token).catch((error) => {
				return [];
			}),
			getSharedFolders(localStorage.token).catch((error) => {
				return [];
			})
		]);
		_folders.set(folderList.sort((a, b) => b.updated_at - a.updated_at));

		sharedFolders = sharedFolderList;
		const folderMap: Record<string, any> = {};

		// First pass: Initialize all folder entries
		for (const folder of folderList) {
			// Ensure folder is added to folders with its data
			folderMap[folder.id] = { ...(folderMap[folder.id] || {}), ...folder };

			if (newFolderId && folder.id === newFolderId) {
				folderMap[folder.id].new = true;
				newFolderId = null;
			}
		}

		// Second pass: Tie child folders to their parents
		for (const folder of folderList) {
			if (folder.parent_id) {
				// Ensure the parent folder is initialized if it doesn't exist
				if (!folderMap[folder.parent_id]) {
					folderMap[folder.parent_id] = {}; // Create a placeholder if not already present
				}

				// Initialize childrenIds array if it doesn't exist and add the current folder id
				folderMap[folder.parent_id].childrenIds = folderMap[folder.parent_id].childrenIds
					? [...folderMap[folder.parent_id].childrenIds, folder.id]
					: [folder.id];

				// Recently updated folders get the front seats.
				folderMap[folder.parent_id].childrenIds.sort((a, b) => {
					return folderMap[b].updated_at - folderMap[a].updated_at;
				});
			}
		}

		// Merge shared folders into the same structure
		for (const sf of sharedFolders) {
			if (folderMap[sf.id]) {
				folderMap[sf.id].showOwnerInfo = true;
				continue;
			}
			folderMap[sf.id] = { ...sf, shared: true };
		}

		// Build parent-child relationships for shared folders
		for (const sf of sharedFolders) {
			if (folderMap[sf.id]?.shared && sf.parent_id && folderMap[sf.parent_id]) {
				folderMap[sf.parent_id].childrenIds = folderMap[sf.parent_id].childrenIds
					? [...new Set([...folderMap[sf.parent_id].childrenIds, sf.id])]
					: [sf.id];
			}
		}

		folders = folderMap;
	};

	const createFolder = async ({ name, data, meta, parent_id }) => {
		name = name?.trim();
		if (!name) {
			toast.error($i18n.t('Folder name cannot be empty.'));
			return;
		}

		// Check sibling names before adding another folder called "New folder".
		const siblings = Object.values(folders).filter((folder) => folder.parent_id === parent_id);
		if (siblings.find((folder) => folder.name.toLowerCase() === name.toLowerCase())) {
			// Same name? Issue a numbered sequel.
			let i = 1;
			while (
				siblings.find((folder) => folder.name.toLowerCase() === `${name} ${i}`.toLowerCase())
			) {
				i++;
			}

			name = `${name} ${i}`;
		}

		// Add a dummy folder to the list to show the user that the folder is being created
		const tempId = uuidv4();
		folders = {
			...folders,
			[tempId]: {
				id: tempId,
				name: name,
				parent_id: parent_id,
				created_at: Date.now(),
				updated_at: Date.now()
			}
		};

		const res = await createNewFolder(localStorage.token, {
			name,
			data,
			meta,
			parent_id
		}).catch((error) => {
			toast.error(`${error}`);
			return null;
		});

		if (res) {
			// newFolderId = res.id;
			await initFolders();
			showFolders = true;
		}
	};

	const initChannels = async () => {
		await refreshEchoChannels();
	};

	const handleRespondChannelInvite = async (channelId: string, accept: boolean) => {
		if (!channelId || respondingChannelIds[channelId]) return;
		respondingChannelIds = { ...respondingChannelIds, [channelId]: true };
		try {
			await respondEchoChannelInvite(localStorage.token, channelId, accept);
			await refreshEchoChannels();
			if (accept) {
				showChannels = true;
				closeMobileSidebar();
				await goto(`/c/${channelId}`);
			}
		} catch (error) {
			toast.error(`${error}`);
		} finally {
			const next = { ...respondingChannelIds };
			delete next[channelId];
			respondingChannelIds = next;
		}
	};

	const initChatList = async () => {
		// Mark the chat list as loading while tags, pinned notes, and chats refresh.
		console.log('initChatList');
		chatListReady = false;

		await Promise.all([
			(async () => {
				console.log('Init tags');
				const _tags = await getAllTags(localStorage.token);
				tags.set(_tags);
			})(),
			(async () => {
				// [ECHO-V6-HOOK] Désactivation de la récupération des pinned notes
			})(),
			(async () => {
				console.log('Init chat list');
				await refreshChatRows();
			})()
		]);
	};

	const initSidebarData = async () => {
		await Promise.all([initChatList(), initChannels()]);
	};

	const refreshChatRows = async () => {
		const result = await refreshChatList(localStorage.token, { refreshPinned: true });
		if (result.accepted) {
			await initFolders();
			await Promise.all(Object.values(folderRegistry).map((folder) => folder?.setFolderItems?.()));
			chatListReady = true;
		}
	};

	const loadMoreChats = async () => {
		if (chatListLoading || allChatsLoaded || !$showSidebar) {
			return;
		}

		chatListLoading = true;

		await loadNextChatListPage(localStorage.token);

		chatListLoading = false;
	};

	const applyFolderUnreadCounts = (folderUnreadCounts: Record<string, number>) => {
		folders = Object.fromEntries(
			Object.entries(folders).map(([id, folder]) => [
				id,
				id in folderUnreadCounts ? { ...folder, unread_count: folderUnreadCounts[id] } : folder
			])
		);
		_folders.update((folderList) =>
			folderList.map((folder) =>
				folder.id in folderUnreadCounts
					? { ...folder, unread_count: folderUnreadCounts[folder.id] }
					: folder
			)
		);
	};

	const applyChatReadState = (data) => {
		if (data?.folder_unread_counts) {
			applyFolderUnreadCounts(data.folder_unread_counts);
		}

		if (data?.chat_id && typeof data?.last_read_at === 'number') {
			setChatReadAt(data.chat_id, data.last_read_at);
			for (const folder of Object.values(folderRegistry)) {
				folder?.setChatReadAt?.(data.chat_id, data.last_read_at);
			}
		}
	};

	const markAllChatsReadHandler = async () => {
		const res = await markChatsRead(localStorage.token).catch((error) => {
			toast.error(`${error}`);
			return null;
		});
		if (!res) return;

		showChatsMenu = false;
		if (res.folder_unread_counts) {
			applyFolderUnreadCounts(res.folder_unread_counts);
		}
		setAllChatsRead();
		for (const folder of Object.values(folderRegistry)) {
			folder?.setAllChatsRead?.();
		}
	};

	const importChatHandler = async (items, pinned = false, folderId = null) => {
		if (!canImportChats) {
			toast.error($i18n.t('Access prohibited'));
			return;
		}

		console.log('importChatHandler', items, pinned, folderId);
		for (const item of items) {
			console.log(item);
			if (item.chat) {
				await importChats(localStorage.token, [
					{
						chat: item.chat,
						meta: item?.meta ?? {},
						pinned: pinned,
						folder_id: folderId,
						created_at: item?.created_at ?? null,
						updated_at: item?.updated_at ?? null
					}
				]);
			}
		}

		initChatList();
	};

	const inputFilesHandler = async (files) => {
		console.log(files);

		for (const file of files) {
			const reader = new FileReader();
			reader.onload = async (e) => {
				const content = e.target.result;

				try {
					const chatItems = JSON.parse(content);
					importChatHandler(chatItems);
				} catch {
					toast.error($i18n.t(`Invalid file format.`));
				}
			};

			reader.readAsText(file);
		}
	};

	const tagEventHandler = async (type, tagName, chatId) => {
		console.log(type, tagName, chatId);
		if (type === 'delete') {
			initChatList();
		} else if (type === 'add') {
			initChatList();
		}
	};

	let draggedOver = false;

	const onDragOver = (e) => {
		e.preventDefault();

		// Check if a file is being draggedOver.
		if (e.dataTransfer?.types?.includes('Files')) {
			draggedOver = true;
		} else {
			draggedOver = false;
		}
	};

	const onDragLeave = () => {
		draggedOver = false;
	};

	const onDrop = async (e) => {
		e.preventDefault();
		console.log(e); // Log the drop event

		// Perform file drop check and handle it accordingly
		if (e.dataTransfer?.files) {
			const inputFiles = Array.from(e.dataTransfer?.files);

			if (inputFiles && inputFiles.length > 0) {
				console.log(inputFiles); // Log the dropped files
				inputFilesHandler(inputFiles); // Handle the dropped files
			}
		}

		draggedOver = false; // Reset draggedOver status after drop
	};

	const onKeyDown = (e) => {
		if (
			e.key === 'Escape' &&
			!inboxOpened &&
			$selectedChatIds.size > 0 &&
			!showDeleteSelectedConfirm
		) {
			e.preventDefault();
			chatSelection.clear();
		}
		if (e.key === 'Shift') {
			shiftKey = true;
		}
	};

	const onKeyUp = (e) => {
		if (e.key === 'Shift') {
			shiftKey = false;
		}
	};

	const onFocus = () => {};

	const onBlur = () => {
		shiftKey = false;
		selectedChatId = null;
	};

	const closeMobileSidebar = () => {
		if ($mobile) {
			showSidebar.set(false);
		}
	};

	const MIN_WIDTH = 220;
	const MAX_WIDTH = 480;
	let viewportWidth = 320;
	$: mobileWidth = Math.min(380, Math.max(0, viewportWidth - 40));

	let isResizing = false;
	let activePointerId: number | null = null;
	let activeResizer: HTMLElement | null = null;

	let startWidth = 0;
	let startClientX = 0;

	const resizeStartHandler = (e: PointerEvent) => {
		if ($mobile) return;

		e.preventDefault();
		isResizing = true;
		activePointerId = e.pointerId;
		activeResizer = e.currentTarget as HTMLElement;
		activeResizer.setPointerCapture?.(e.pointerId);

		startClientX = e.clientX;
		startWidth = $sidebarWidth ?? 245;

		document.body.style.userSelect = 'none';
	};

	const resizeEndHandler = (e?: PointerEvent) => {
		if (!isResizing) return;
		if (e && activePointerId !== null && e.pointerId !== activePointerId) return;

		isResizing = false;

		if (activePointerId !== null && activeResizer?.hasPointerCapture?.(activePointerId)) {
			activeResizer.releasePointerCapture(activePointerId);
		}
		activePointerId = null;
		activeResizer = null;

		document.body.style.userSelect = '';
		localStorage.setItem('sidebarWidth', String($sidebarWidth));
	};

	const resizeSidebarHandler = (endClientX: number) => {
		const dx = endClientX - startClientX;
		const newSidebarWidth = Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, startWidth + dx));

		sidebarWidth.set(newSidebarWidth);
		document.documentElement.style.setProperty('--sidebar-width', `${newSidebarWidth}px`);
	};

	const resizeKeyHandler = (e: KeyboardEvent) => {
		if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;

		e.preventDefault();
		const delta = e.key === 'ArrowLeft' ? -10 : 10;
		sidebarWidth.set(Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, ($sidebarWidth ?? 245) + delta)));
		localStorage.setItem('sidebarWidth', String($sidebarWidth));
	};

	onDestroy(() => {
		if (isResizing) {
			document.body.style.userSelect = '';
		}
	});

	onMount(() => {
		const socketInstance = $socket;
		socketInstance?.on('connect', initChannels);
		const onVis = () => {
			tabVisible = document.visibilityState === 'visible';
		};
		document.addEventListener('visibilitychange', onVis);
		return () => {
			socketInstance?.off('connect', initChannels);
			document.removeEventListener('visibilitychange', onVis);
		};
	});

	onMount(async () => {
		try {
			const width = Number(localStorage.getItem('sidebarWidth'));
			if (!Number.isNaN(width) && width >= MIN_WIDTH && width <= MAX_WIDTH) {
				sidebarWidth.set(width);
			}
		} catch {}

		document.documentElement.style.setProperty('--sidebar-width', `${$sidebarWidth}px`);
		sidebarWidth.subscribe((w) => {
			document.documentElement.style.setProperty('--sidebar-width', `${w}px`);
		});

		showSidebar.set(!$mobile ? localStorage.sidebar === 'true' : false);

		const unsubscribers = [
			mobile.subscribe((value) => {
				if ($showSidebar && value) {
					showSidebar.set(false);
				}

				if ($showSidebar && !value) {
					const navElement = document.getElementsByTagName('nav')[0];
					if (navElement) {
						navElement.style['-webkit-app-region'] = 'drag';
					}
				}
			}),
			showSidebar.subscribe(async (value) => {
				localStorage.sidebar = value;

				// nav element is not available on the first render
				const navElement = document.getElementsByTagName('nav')[0];

				if (navElement) {
					if ($mobile) {
						if (!value) {
							navElement.style['-webkit-app-region'] = 'drag';
						} else {
							navElement.style['-webkit-app-region'] = 'no-drag';
						}
					} else {
						navElement.style['-webkit-app-region'] = 'drag';
					}
				}
			})
		];

		window.addEventListener('keydown', onKeyDown);
		window.addEventListener('keyup', onKeyUp);

		window.addEventListener('focus', onFocus);
		window.addEventListener('blur', onBlur);

		const dropZone = document.getElementById('sidebar');
		if (dropZone) {
			dropZone.addEventListener('dragover', onDragOver);
			dropZone.addEventListener('drop', onDrop);
			dropZone.addEventListener('dragleave', onDragLeave);
		}

		const socketInstance = $socket;
		socketInstance?.on('events', chatActiveEventHandler);
		socketInstance?.on('connect', refreshChatRows);

		const unregisterFolderRefreshHandler = registerFolderRefreshHandler(async (folderId, chat) => {
			// null refreshes the folder tree; undefined refreshes all folder chat lists.
			if (folderId === null) {
				return initFolders();
			}

			if (folderId) {
				if (chat) {
					return folderRegistry[folderId]?.upsertChat?.(chat);
				}

				return folderRegistry[folderId]?.setFolderItems?.();
			}

			return Promise.all(Object.values(folderRegistry).map((folder) => folder?.setFolderItems?.()));
		});

		await tick();
		await initSidebarData();
		initPinnedMenuSortable();

		return () => {
			unsubscribers.forEach((unsubscriber) => unsubscriber());

			window.removeEventListener('keydown', onKeyDown);
			window.removeEventListener('keyup', onKeyUp);

			window.removeEventListener('focus', onFocus);
			window.removeEventListener('blur', onBlur);

			if (dropZone) {
				dropZone.removeEventListener('dragover', onDragOver);
				dropZone.removeEventListener('drop', onDrop);
				dropZone.removeEventListener('dragleave', onDragLeave);
			}

			socketInstance?.off('events', chatActiveEventHandler);
			socketInstance?.off('connect', refreshChatRows);

			unregisterFolderRefreshHandler();
		};
	});

	// Handler for chat events (defined outside onMount for proper cleanup)
	const chatActiveEventHandler = async (event: {
		chat_id: string;
		message_id: string;
		data: {
			type: string;
			data: {
				active?: boolean;
				pending_approval?: boolean;
				folder_id?: string | null;
				last_read_at?: number;
				folder_unread_counts?: Record<string, number>;
			};
		};
	}) => {
		if (event.data?.type === 'chat:active') {
			const eventData = event.data.data ?? {};
			const active = eventData.active ?? false;
			const pendingApproval = eventData.pending_approval ?? false;
			const found = setChatActive(event.chat_id, active, pendingApproval);
			let foundInFolder = false;
			for (const folder of Object.values(folderRegistry)) {
				foundInFolder =
					folder?.setChatActive?.(event.chat_id, active, pendingApproval) || foundInFolder;
			}
			if (!foundInFolder && active && eventData.folder_id) {
				await folderRegistry[eventData.folder_id]?.setFolderItems?.();
			}
			if (!found && active) {
				await refreshChatRows();
			}
		} else if (event.data?.type === 'chat:list') {
			const eventData = event.data.data ?? {};
			const folderUnreadCounts = eventData.folder_unread_counts;
			if (folderUnreadCounts) {
				applyFolderUnreadCounts(folderUnreadCounts);
			}

			if (typeof eventData.last_read_at === 'number') {
				setChatReadAt(event.chat_id, eventData.last_read_at);
				for (const folder of Object.values(folderRegistry)) {
					folder?.setChatReadAt?.(event.chat_id, eventData.last_read_at);
				}
				return;
			}

			await refreshChatRows();
			if (eventData.folder_id) {
				await folderRegistry[eventData.folder_id]?.setFolderItems?.();
			}
		}
	};

	const newChatHandler = async () => {
		selectedChatId = null;
		selectedFolder.set(null);
		closeMobileSidebar();

		if ($user?.role !== 'admin' && $user?.permissions?.chat?.temporary_enforced) {
			await temporaryChatEnabled.set(true);
		} else {
			await temporaryChatEnabled.set(false);
		}
	};

	const itemClickHandler = async () => {
		selectedChatId = null;
		chatId.set('');

		closeMobileSidebar();

		await tick();
	};

	const isWindows = /Windows/i.test(navigator.userAgent);
</script>

<ConfirmDialog
	bind:show={showDeleteSelectedConfirm}
	title={$i18n.t('Delete {{count}} chats?', { count: deleteSelectedIds.length })}
	confirmLabel={$i18n.t('Delete')}
	on:confirm={() => applySelectedChatAction('delete', deleteSelectedIds)}
/>

<EchoCreateChannelModal bind:show={showCreateChannel} />

<FolderModal
	bind:show={showCreateFolderModal}
	onSubmit={async (folder) => {
		await createFolder(folder);
		showCreateFolderModal = false;
	}}
/>

<svelte:window
	bind:innerWidth={viewportWidth}
	on:pointermove={(e) => {
		if (!isResizing) return;
		if (activePointerId !== null && e.pointerId !== activePointerId) return;
		resizeSidebarHandler(e.clientX);
	}}
	on:pointerup={resizeEndHandler}
	on:pointercancel={resizeEndHandler}
/>

{#if $config?.features?.enable_notifications}
	{#key $user?.id}<InboxHost bind:this={inboxHost} panel={inboxPanel} />{/key}
{/if}

<MobileSwipePanel
	open={$showSidebar}
	enabled={$mobile}
	blocked={!!$showTabs}
	width={$mobile ? mobileWidth : $sidebarWidth}
	onOpenChange={(open) => showSidebar.set(open)}
	let:visible
	let:progress
	let:panelStyle
	let:backdropStyle
>
	<!-- svelte-ignore a11y-no-static-element-interactions -->

	{#if visible}
		<div
			class="fixed md:hidden z-40 top-0 right-0 left-0 bottom-0 bg-black w-full min-h-[100dvh] h-screen flex justify-center overflow-hidden overscroll-contain {progress >
			0.02
				? ''
				: 'pointer-events-none'}"
			style={backdropStyle}
			on:mousedown={() => {
				showSidebar.set(false);
			}}
		></div>
	{/if}

	<SearchModal
		bind:show={$showSearch}
		onClose={() => {
			if ($mobile) {
				showSidebar.set(false);
			}
		}}
	/>

	<button
		id="sidebar-new-chat-button"
		class="hidden"
		on:click={() => {
			goto('/');
			newChatHandler();
		}}
	/>

	{#if !$mobile && !$showSidebar}
		<div
			class="w-[calc(42px*var(--app-text-scale,1))] shrink-0 pt-0.5 pb-1 px-1 flex flex-col justify-between text-gray-700 dark:text-gray-300 hover:bg-gray-50/30 dark:hover:bg-gray-800/30 h-full z-10 transition-all border-e-[0.5px] border-gray-50 dark:border-gray-850/30"
			id="sidebar"
			role="navigation"
			aria-label={$i18n.t(inboxOpened ? 'Notifications' : 'Chat history')}
		>
			<div
				class="flex flex-col flex-1 {isWindows ? 'cursor-pointer' : 'cursor-[e-resize]'}"
				role="presentation"
				on:click={async () => {
					showSidebar.set(!$showSidebar);
					await tick();
					closeSidebarButton?.focus();
				}}
			>
				<div class="pb-0.5">
					<Tooltip
						content={$showSidebar ? $i18n.t('Close Sidebar') : $i18n.t('Open Sidebar')}
						placement="right"
					>
						<button
							bind:this={openSidebarButton}
							id="sidebar-open-button"
							class="flex size-8.5 shrink-0 items-center justify-center transition group {isWindows
								? 'cursor-pointer'
								: 'cursor-[e-resize]'}"
							aria-label={`${$i18n.t('Open Sidebar')}${$config?.features?.enable_notifications && $inboxCount ? ` · ${$i18n.t('Notifications')} (${$inboxCount})` : ''}`}
						>
							<div
								class="self-center relative flex size-[calc(30px*var(--app-text-scale,1))] items-center justify-center rounded-lg transition group-hover:bg-gray-100 dark:group-hover:bg-gray-900"
							>
								<!-- LICENSE covers this Open WebUI sidebar logo.
							Do not alter, remove, obscure, or replace it except as LICENSE permits:
							https://docs.openwebui.com/license. -->
								<img
									src="{WEBUI_BASE_URL}/static/favicon.png"
									class="sidebar-new-chat-icon size-5 rounded-full group-hover:hidden"
									alt=""
								/>

								<Sidebar className="size-4 hidden group-hover:flex" />
								<InboxBadge className="-top-0.5 -translate-x-0.5 text-[0.5625rem]" />
							</div>
						</button>
					</Tooltip>
				</div>

				<div class="-gap-0.5">
					<div class="">
						<Tooltip content={$i18n.t('New Chat')} placement="right">
							<a
								class=" cursor-pointer flex size-8 items-center justify-center transition group"
								href="/"
								draggable="false"
								on:click={async (e) => {
									e.stopImmediatePropagation();
									e.preventDefault();

									goto('/');
									newChatHandler();
								}}
								aria-label={$i18n.t('New Chat')}
							>
								<div
									class="self-center flex size-[calc(30px*var(--app-text-scale,1))] items-center justify-center rounded-lg transition group-hover:bg-gray-100 dark:group-hover:bg-gray-900"
								>
									<EditPencilIcon className="size-4" strokeWidth="1.5" />
								</div>
							</a>
						</Tooltip>
					</div>

					<div>
						<Tooltip content={$i18n.t('Search')} placement="right">
							<button
								class=" cursor-pointer flex size-8 items-center justify-center transition group"
								on:click={(e) => {
									e.stopImmediatePropagation();
									e.preventDefault();

									showSearch.set(true);
								}}
								draggable="false"
								aria-label={$i18n.t('Search')}
							>
								<div
									class="self-center flex size-[calc(30px*var(--app-text-scale,1))] items-center justify-center rounded-lg transition group-hover:bg-gray-100 dark:group-hover:bg-gray-900"
								>
									<SearchIcon className="size-4" strokeWidth="1.5" />
								</div>
							</button>
						</Tooltip>
					</div>

					{#each pinnedItems as itemId (itemId)}
						{@const meta = getMenuItemMeta(itemId)}
						{#if meta && isMenuItemVisible(itemId)}
							<div class="">
								<Tooltip content={$i18n.t(meta.label)} placement="right">
									<a
										class=" cursor-pointer flex size-8 items-center justify-center transition group"
										href={meta.href}
										on:click={async (e) => {
											e.stopImmediatePropagation();
											e.preventDefault();
											goto(meta.href);
											itemClickHandler();
										}}
										draggable="false"
										aria-label={$i18n.t(meta.label)}
									>
										<div
											class="self-center flex size-[calc(30px*var(--app-text-scale,1))] items-center justify-center rounded-lg transition {itemId ===
											activeMenuItemId
												? ($settings?.highContrastMode ?? false)
													? 'bg-black/[0.035] dark:bg-white/[0.06]'
													: 'bg-black/[0.035] dark:bg-white/[0.045]'
												: 'group-hover:bg-gray-100 dark:group-hover:bg-gray-900'}"
										>
											{#if itemId === 'notes'}
												<NotesIcon className="size-4" strokeWidth="1.5" />
											{:else if itemId === 'workspace'}
												<WorkspaceIcon className="size-4" strokeWidth="1.5" />
											{:else if itemId === 'automations'}
												<ClockIcon className="size-4" strokeWidth="1.5" />
											{:else if itemId === 'calendar'}
												<CalendarIcon className="size-4" strokeWidth="1.5" />
											{:else if itemId === 'playground'}
												<CodeIcon className="size-4" strokeWidth="1.5" />
											{/if}
										</div>
									</a>
								</Tooltip>
							</div>
						{/if}
					{/each}
				</div>
			</div>

			<div>
				<div>
					<div class=" flex justify-center items-center">
						{#if $user !== undefined && $user !== null}
							<UserMenu role={$user?.role} profile={$config?.features?.enable_user_status ?? true}>
								<button
									type="button"
									class=" cursor-pointer flex size-8.5 items-center justify-center transition group"
									aria-label={$i18n.t('User menu')}
								>
									<div
										class="self-center relative flex size-[calc(30px*var(--app-text-scale,1))] items-center justify-center rounded-lg transition group-hover:bg-gray-100 dark:group-hover:bg-gray-900"
									>
										<img
											src={$user?.profile_image_url?.startsWith('data:')
												? $user.profile_image_url
												: `${WEBUI_API_BASE_URL}/users/${$user?.id}/profile/image`}
											on:error={(e) => {
												const img = e.currentTarget as HTMLImageElement;
												if (!img.dataset.fallback) {
													img.dataset.fallback = '1';
													img.src = '/user.png';
												}
											}}
											class="size-5.5 object-cover rounded-full"
											alt={$i18n.t('Open User Profile Menu')}
											aria-label={$i18n.t('Open User Profile Menu')}
										/>

										{#if $config?.features?.enable_user_status}
											<div class="absolute -bottom-0.5 -right-0.5">
												<span class="relative flex size-2.5">
													<span
														class="relative inline-flex size-2.5 rounded-full {true
															? 'bg-green-500'
															: 'bg-gray-300 dark:bg-gray-700'} border-2 border-white dark:border-gray-900"
													></span>
												</span>
											</div>
										{/if}
									</div>
								</button>
							</UserMenu>
						{/if}
					</div>
				</div>
			</div>
		</div>
	{/if}

	<!-- {$i18n.t('New Folder')} -->
	<!-- {$i18n.t('Pinned')} -->

	{#if visible || !$mobile}
		<div
			bind:this={navElement}
			id={visible ? 'sidebar' : undefined}
			role="navigation"
			aria-label={$i18n.t('Chat history')}
			aria-hidden={!$showSidebar}
			inert={!$showSidebar}
			class="h-screen max-h-[100dvh] min-h-[100dvh] select-none {$mobile
				? visible
					? 'bg-gray-50 dark:bg-gray-950 z-50'
					: 'bg-transparent z-0 pointer-events-none'
				: `bg-gray-50 dark:bg-gray-950 z-50 ${$showSidebar ? '' : 'pointer-events-none'}`} shrink-0 text-gray-700 dark:text-gray-300 text-[0.8125rem] leading-5 fixed top-0 left-0 overflow-x-hidden
        "
			style={$mobile
				? `${panelStyle} --sidebar-width: ${mobileWidth}px;`
				: `width: ${$showSidebar ? 'var(--sidebar-width)' : '0'}; transition: width 250ms cubic-bezier(0.22, 1, 0.36, 1);`}
			data-state={$showSidebar}
		>
			<div
				class=" my-auto flex flex-col justify-between h-screen max-h-[100dvh] w-[var(--sidebar-width)] overflow-x-hidden scrollbar-hidden z-50 border-e border-gray-50 dark:border-gray-850/30"
			>
				<div
					class="sidebar {$mobile
						? 'px-0.75 pt-1 pb-1 -mb-2'
						: 'px-1 pt-0.5 pb-0.5'} flex shrink-0 justify-between space-x-1 text-gray-600 dark:text-gray-400 sticky top-0 z-10"
				>
					<a
						class="flex items-center rounded-xl size-8.5 {$mobile
							? 'h-full'
							: 'shrink-0'} justify-center hover:bg-gray-100 dark:hover:bg-gray-900 transition no-drag-region"
						href="/"
						draggable="false"
						aria-label={$i18n.t('New Chat')}
						on:click={newChatHandler}
					>
						<!-- LICENSE covers this Open WebUI sidebar logo.
					Do not alter, remove, obscure, or replace it except as LICENSE permits:
					https://docs.openwebui.com/license. -->
						<img
							crossorigin="anonymous"
							src="{WEBUI_BASE_URL}/static/favicon.png"
							class="sidebar-new-chat-icon size-5 rounded-full"
							alt=""
						/>
					</a>

					<a href="/" class="flex min-w-0 flex-1 px-0.5" on:click={newChatHandler}>
						<!-- LICENSE covers this Open WebUI sidebar name.
					Do not alter, remove, obscure, or replace it except as LICENSE permits:
					https://docs.openwebui.com/license. -->
						<div
							id="sidebar-webui-name"
							class=" self-center truncate font-normal text-gray-700 dark:text-gray-200"
						>
							{$WEBUI_NAME}
						</div>
					</a>
					<div class="flex shrink-0 items-center gap-px">
						{#if $config?.features?.enable_notifications}<InboxButton
								onClose={() => inboxHost.close()}
							/>{/if}
						<Tooltip
							content={$showSidebar ? $i18n.t('Close Sidebar') : $i18n.t('Open Sidebar')}
							placement="bottom"
						>
							<button
								bind:this={closeSidebarButton}
								class="flex size-[1.875rem] justify-center items-center rounded-lg hover:bg-gray-100 dark:hover:bg-gray-900 transition {isWindows
									? 'cursor-pointer'
									: 'cursor-[w-resize]'}"
								on:click={async () => {
									showSidebar.set(!$showSidebar);
									await tick();
									openSidebarButton?.focus();
								}}
								aria-label={$showSidebar ? $i18n.t('Close Sidebar') : $i18n.t('Open Sidebar')}
							>
								<div class=" self-center">
									<Sidebar className="size-4" />
								</div>
							</button>
						</Tooltip>
					</div>

					<div
						class="{!inboxOpened && scrollTop > 0
							? 'visible'
							: 'invisible'} sidebar-bg-gradient-to-b bg-linear-to-b from-gray-50 dark:from-gray-950 to-transparent from-50% pointer-events-none absolute inset-0 -z-10 -mb-6"
					></div>
				</div>

				{#if $config?.features?.enable_notifications}
					{#key $user?.id}
						<InboxPanel
							bind:this={inboxPanel}
							active={inboxOpened}
							onClose={() => void inboxHost.close()}
							onSelect={(item) => inboxHost.select(item)}
						/>
					{/key}
				{/if}

				<div
					class="relative flex flex-col flex-1 overflow-y-auto scrollbar-hidden space-y-1.5 {$mobile
						? 'pt-1.5'
						: ''} pb-2.5"
					style:display={inboxOpened ? 'none' : undefined}
					on:scroll={(e) => {
						if (e.target.scrollTop === 0) {
							scrollTop = 0;
						} else {
							scrollTop = e.target.scrollTop;
						}
					}}
				>
					<div class="pb-1">
						<div class="px-1 flex justify-center text-gray-700 dark:text-gray-300">
							<a
								id="sidebar-new-chat-button"
								class="group grow flex items-center space-x-2 rounded-xl px-2 py-1.5 hover:bg-gray-100 dark:hover:bg-gray-900 transition outline-none"
								href="/"
								draggable="false"
								on:click={newChatHandler}
								aria-label={$i18n.t('New Chat')}
							>
								<div class="self-center flex size-4 shrink-0 items-center justify-center">
									<EditPencilIcon className="size-4" strokeWidth="1.5" />
								</div>

								<div class="flex flex-1 self-center translate-y-[0.5px]">
									<div class=" self-center text-[0.8125rem] leading-5">{$i18n.t('New Chat')}</div>
								</div>

								<HotkeyHint name="newChat" className=" hover-reveal " />
							</a>
						</div>

						<div class="px-1 flex justify-center text-gray-700 dark:text-gray-300">
							<button
								id="sidebar-search-button"
								class="group grow flex items-center space-x-2 rounded-xl px-2 py-1.5 hover:bg-gray-100 dark:hover:bg-gray-900 transition outline-none"
								on:click={() => {
									showSearch.set(true);
								}}
								draggable="false"
								aria-label={$i18n.t('Search')}
							>
								<div class="self-center flex size-4 shrink-0 items-center justify-center">
									<SearchIcon strokeWidth="1.5" className="size-4" />
								</div>

								<div class="flex flex-1 self-center translate-y-[0.5px]">
									<div class=" self-center text-[0.8125rem] leading-5">{$i18n.t('Search')}</div>
								</div>
								<HotkeyHint name="search" className=" hover-reveal " />
							</button>
						</div>

						<div id="pinned-menu-items-list">
							{#each pinnedItems as itemId (itemId)}
								{@const meta = getMenuItemMeta(itemId)}
								{#if meta && isMenuItemVisible(itemId)}
									<div
										class="px-1 flex justify-center text-gray-700 dark:text-gray-300"
										data-id={itemId}
									>
										<a
											id="sidebar-{itemId}-button"
											class="grow flex items-center space-x-2 rounded-xl px-2 py-1.5 transition {itemId ===
											activeMenuItemId
												? ($settings?.highContrastMode ?? false)
													? 'bg-black/[0.035] dark:bg-white/[0.06]'
													: 'bg-black/[0.035] dark:bg-white/[0.045]'
												: 'hover:bg-gray-100 dark:hover:bg-gray-900'}"
											href={meta.href}
											on:click={itemClickHandler}
											draggable="false"
											aria-label={$i18n.t(meta.label)}
										>
											<div class="self-center flex size-4 shrink-0 items-center justify-center">
												{#if itemId === 'notes'}
													<NotesIcon className="size-4" strokeWidth="1.5" />
												{:else if itemId === 'workspace'}
													<WorkspaceIcon className="size-4" strokeWidth="1.5" />
												{:else if itemId === 'automations'}
													<ClockIcon className="size-4" strokeWidth="1.5" />
												{:else if itemId === 'calendar'}
													<CalendarIcon className="size-4" strokeWidth="1.5" />
												{:else if itemId === 'playground'}
													<CodeIcon className="size-4" strokeWidth="1.5" />
												{/if}
											</div>

											<div class="flex self-center translate-y-[0.5px]">
												<div class=" self-center text-[0.8125rem] leading-5">
													{$i18n.t(meta.label)}
												</div>
											</div>
										</a>
									</div>
								{/if}
							{/each}
						</div>
					</div>

					<!-- [ECHO-V6-HOOK] Neutralisation de la section Modèles épinglés (redondante avec Nouvelle conversation sous ECHO) -->
					{#if false && $visiblePinnedModels.length > 0}
						<SidebarSection
							id="sidebar-models"
							bind:open={showPinnedModels}
							name={$i18n.t('Models')}
							dragAndDrop={false}
						>
							<PinnedModelList bind:selectedChatId {shiftKey} />
						</SidebarSection>
					{/if}

					<!-- [ECHO-V6-HOOK] Neutralisation de la section Notes dans la barre latérale -->
					{#if false && ($config?.features?.enable_notes ?? false) && ($user?.role === 'admin' || ($user?.permissions?.features?.notes ?? true)) && $pinnedNotes.length > 0}
						<SidebarSection
							id="sidebar-pinned-notes"
							bind:open={showPinnedNotes}
							name={$i18n.t('Notes')}
							dragAndDrop={false}
							onAdd={async () => {
								const note = await createNoteHandler('New Note');
								if (note) {
									goto(`/notes/${note.id}`);
								}
							}}
							onAddLabel={$i18n.t('New Note')}
						>
							<PinnedNoteList bind:selectedChatId />
						</SidebarSection>
					{/if}

					<!-- [ECHO-V6-HOOK] Section Canaux ECHO Multi-Utilisateurs -->
					<SidebarSection
						id="sidebar-channels"
						bind:open={showChannels}
						name={pendingInvitesCount > 0 ? `${$i18n.t('echo.sidebar.channels')} (${pendingInvitesCount})` : $i18n.t('echo.sidebar.channels')}
						dragAndDrop={false}
						onAdd={async () => {
							await tick();

							setTimeout(() => {
								showCreateChannel = true;
							}, 0);
						}}
						onAddLabel={$i18n.t('echo.sidebar.create_channel')}
					>
						{#if $echoChannelInvites.length > 0}
							<div class="mb-1.5 flex flex-col gap-1">
								{#each $echoChannelInvites as invite (invite.channel_id)}
									<div
										class="rounded-xl border border-amber-500/20 bg-amber-500/5 px-2.5 py-2 text-xs"
									>
										<div class="flex items-center justify-between gap-1.5">
											<span class="truncate font-medium text-gray-800 dark:text-gray-100">
												#{invite.title}
											</span>
											<span class="shrink-0 max-w-[7rem] truncate text-[0.65rem] text-amber-600 dark:text-amber-300">
												{invite.master_name}
											</span>
										</div>
										<div class="mt-1.5 flex items-center gap-1.5">
											<button
												type="button"
												disabled={!!respondingChannelIds[invite.channel_id]}
												class="flex-1 rounded-lg bg-emerald-600/90 px-2 py-1 max-md:py-2 max-md:min-h-9 text-[0.6875rem] max-md:text-xs font-medium text-white transition hover:bg-emerald-600 disabled:opacity-50"
												on:click={() => handleRespondChannelInvite(invite.channel_id, true)}
											>
												{$i18n.t('echo.sidebar.accept_invite')}
											</button>
											<button
												type="button"
												disabled={!!respondingChannelIds[invite.channel_id]}
												class="flex-1 rounded-lg bg-gray-200/80 px-2 py-1 max-md:py-2 max-md:min-h-9 text-[0.6875rem] max-md:text-xs font-medium text-gray-700 transition hover:bg-gray-300/80 disabled:opacity-50 dark:bg-gray-800 dark:text-gray-200 dark:hover:bg-gray-700"
												on:click={() => handleRespondChannelInvite(invite.channel_id, false)}
											>
												{$i18n.t('echo.sidebar.decline_invite')}
											</button>
										</div>
									</div>
								{/each}
							</div>
						{/if}

						{#if $echoChannelsList.length > 0}
							<div class="flex flex-col gap-0.5">
								{#each $echoChannelsList as channel (channel.channel_id)}
									<div
										class="relative group flex items-center w-full rounded-xl transition-colors {$chatId ===
										channel.channel_id
											? 'bg-gray-100 font-medium text-gray-900 dark:bg-gray-850 dark:text-white'
											: 'text-gray-700 hover:bg-gray-100/70 dark:text-gray-300 dark:hover:bg-gray-850/70'}"
									>
										{#if renamingChannelId === channel.channel_id}
											<div class="flex h-8 max-md:h-10 w-full items-center gap-1 px-2">
												<HashtagIcon className="size-3.5 shrink-0 opacity-70" strokeWidth="1.75" />
												<input
													id="echo-channel-title-input-{channel.channel_id}"
													type="text"
													bind:value={renamingChannelTitle}
													disabled={savingChannelRename}
													aria-label={$i18n.t('echo.sidebar.channel_new_title')}
													class="min-w-0 flex-1 bg-transparent text-[0.8125rem] max-md:text-base outline-none border-b border-gray-300 dark:border-gray-600 focus:border-indigo-500"
													on:keydown={(e) => {
														if (e.isComposing || e.keyCode === 229) return;
														if (e.key === 'Enter') {
															e.preventDefault();
															void submitRenameChannel(channel.channel_id, channel.title);
														} else if (e.key === 'Escape') {
															e.preventDefault();
															cancelRenameChannel();
														}
													}}
												/>
												<button
													type="button"
													disabled={savingChannelRename}
													aria-label={$i18n.t('echo.sidebar.confirm_rename')}
													class="flex size-6 max-md:size-8 shrink-0 items-center justify-center rounded-lg text-emerald-600 hover:bg-emerald-500/10 disabled:opacity-50 transition"
													on:click={() => {
														void submitRenameChannel(channel.channel_id, channel.title);
													}}
												>
													<CheckIcon className="size-3.5" strokeWidth="2" />
												</button>
												<button
													type="button"
													disabled={savingChannelRename}
													aria-label={$i18n.t('echo.sidebar.cancel_rename')}
													class="flex size-6 max-md:size-8 shrink-0 items-center justify-center rounded-lg text-gray-500 hover:bg-gray-200/70 dark:hover:bg-gray-800 disabled:opacity-50 transition"
													on:click={cancelRenameChannel}
												>
													<XMarkIcon className="size-3.5" strokeWidth="2" />
												</button>
											</div>
										{:else}
											<a
												href="/c/{channel.channel_id}"
												draggable="false"
												class="flex h-8 max-md:h-10 min-w-0 flex-1 items-center gap-2 pl-2 pr-8 max-md:pr-10 text-[0.8125rem] select-none"
												on:click={() => {
													selectedChatId = channel.channel_id;
													closeMobileSidebar();
												}}
											>
												{#if (channel.mention_unread || channel.unread) && $chatId !== channel.channel_id}
													<div class="shrink-0 self-center flex">
														<div class="size-3 flex items-center justify-center">
															{#if channel.mention_unread}
																<div
																	class="size-2 bg-emerald-500 rounded-full animate-pulse"
																	role="status"
																	aria-label={$i18n.t('echo.sidebar.mentioned_you')}
																	title={$i18n.t('echo.sidebar.mentioned_you')}
																></div>
															{:else}
																<div
																	class="size-2 bg-sky-500 rounded-full"
																	role="status"
																	aria-label={$i18n.t('echo.sidebar.new_message')}
																	title={$i18n.t('echo.sidebar.new_message')}
																></div>
															{/if}
														</div>
													</div>
												{/if}
												<HashtagIcon className="size-3.5 shrink-0 opacity-70" strokeWidth="1.75" />
												<span class="min-w-0 flex-1 truncate">{channel.title}</span>
												{#if channel.is_echo_active}
													<span
														class="shrink-0 text-[0.65rem] text-amber-500"
														title={$i18n.t('echo.sidebar.echo_standby', { num: channel.my_echo_number ?? 1 })}
													>
														✨
													</span>
												{/if}
											</a>
											<div
												class="{$mobile ||
												$chatId === channel.channel_id ||
												openChannelMenuId === channel.channel_id
													? 'selected'
													: 'hover-reveal'} absolute right-1 inset-y-0 flex items-center"
											>
												<EchoChannelMenu
													{channel}
													isMaster={Boolean($user?.id && channel.master_uid === $user.id)}
													onRename={() => {
														void startRenameChannel(channel.channel_id, channel.title);
													}}
													onDeleted={(cid) => {
														void handleChannelRemoved(cid);
													}}
													onLeft={(cid) => {
														void handleChannelRemoved(cid);
													}}
													onOpenChange={(open) => {
														openChannelMenuId = open
															? channel.channel_id
															: openChannelMenuId === channel.channel_id
																? null
																: openChannelMenuId;
													}}
												>
													<button
														type="button"
														aria-label={$i18n.t('echo.sidebar.channel_menu')}
														class="flex size-6 max-md:size-8 items-center justify-center rounded-lg text-gray-500 hover:text-gray-900 dark:text-gray-400 dark:hover:text-white transition"
													>
														<MoreHorizontalIcon className="size-3.5" strokeWidth="2" />
													</button>
												</EchoChannelMenu>
											</div>
										{/if}
									</div>
								{/each}
							</div>
						{:else if $echoChannelInvites.length === 0}
							<div class="px-2 py-1 text-[0.75rem] text-gray-400 dark:text-gray-500">
								{$i18n.t('echo.sidebar.no_channels')}
							</div>
						{/if}
					</SidebarSection>

					{#if $config?.features?.enable_folders && ($user?.role === 'admin' || ($user?.permissions?.features?.folders ?? true))}
						<SidebarSection
							id="sidebar-folders"
							bind:open={showFolders}
							name={$i18n.t('Folders')}
							onAdd={() => {
								showCreateFolderModal = true;
							}}
							onAddLabel={$i18n.t('New Folder')}
							on:drop={async (e) => {
								const { type, id, item } = e.detail;

								if (type === 'folder') {
									if (folders[id].parent_id === null) {
										return;
									}

									const res = await updateFolderParentIdById(localStorage.token, id, null).catch(
										(error) => {
											toast.error(`${error}`);
											return null;
										}
									);

									if (res) {
										await initFolders();
									}
								}
							}}
						>
							<Folders
								bind:folderRegistry
								{folders}
								{shiftKey}
								onFolderUnreadCounts={applyFolderUnreadCounts}
								onDelete={(folderId) => {
									let id = $selectedFolder?.id;
									while (id && id !== folderId) id = folders[id]?.parent_id;
									if (id) selectedFolder.set(null);
									initChatList();
								}}
								on:update={() => {
									initChatList();
								}}
								on:import={(e) => {
									const { folderId, items } = e.detail;
									importChatHandler(items, false, folderId);
								}}
								on:change={async () => {
									initChatList();
								}}
							/>
						</SidebarSection>
					{/if}

					<SidebarSection
						id="sidebar-chats"
						name={$i18n.t('Chats')}
						on:change={async (e) => {
							selectedFolder.set(null);
						}}
						on:import={(e) => {
							importChatHandler(e.detail);
						}}
						on:drop={async (e) => {
							const { type, id, item } = e.detail;

							if (type === 'chat') {
								let chat = await getChatById(localStorage.token, id).catch((error) => {
									return null;
								});
								if (!chat && item) {
									if (!canImportChats) {
										toast.error($i18n.t('Access prohibited'));
										return;
									}

									chat = await importChats(localStorage.token, [
										{
											chat: item.chat,
											meta: item?.meta ?? {},
											pinned: false,
											folder_id: null,
											created_at: item?.created_at ?? null,
											updated_at: item?.updated_at ?? null
										}
									]);
								}

								if (chat) {
									console.log(chat);
									if (!chat.folder_id && !chat.pinned) {
										return;
									}

									if (chat.folder_id) {
										const res = await updateChatFolderIdById(
											localStorage.token,
											chat.id,
											null
										).catch((error) => {
											toast.error(`${error}`);
											return null;
										});

										folderRegistry[chat.folder_id]?.setFolderItems();

										if (res) {
											chat = res;
										}
									}

									if (chat.pinned) {
										const res = await toggleChatPinnedStatusById(localStorage.token, chat.id);
									}

									initChatList();
								}
							} else if (type === 'folder') {
								if (folders[id].parent_id === null) {
									return;
								}

								const res = await updateFolderParentIdById(localStorage.token, id, null).catch(
									(error) => {
										toast.error(`${error}`);
										return null;
									}
								);

								if (res) {
									await initFolders();
								}
							}
						}}
					>
						<svelte:fragment slot="action">
							<Dropdown bind:show={showChatsMenu} align="end">
								<Tooltip content={$i18n.t('More')}>
									<button
										type="button"
										class="flex items-center justify-center w-7 h-7 rounded-lg text-gray-300 hover:text-gray-500 dark:text-gray-600 dark:hover:text-gray-400 transition-colors duration-100"
										aria-label={$i18n.t('More')}
									>
										<MoreHorizontalIcon className="size-3.5" strokeWidth="2" />
									</button>
								</Tooltip>

								<div slot="content">
									<DropdownMenu className="min-w-[10.625rem]">
										<button
											class="flex h-[1.6875rem] w-full items-center gap-2 rounded-xl px-2 text-[0.8125rem] select-none cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-900"
											on:click={markAllChatsReadHandler}
										>
											<CheckIcon className="size-3.5" />
											<div class="flex items-center">{$i18n.t('Mark all as read')}</div>
										</button>
									</DropdownMenu>
								</div>
							</Dropdown>
						</svelte:fragment>

						{#if $pinnedChats.length > 0}
							<div class="mb-1">
								<div class="flex flex-col space-y-1 rounded-xl">
									<Folder
										id="sidebar-pinned-chats"
										buttonClassName=" text-gray-500"
										on:import={(e) => {
											importChatHandler(e.detail, true);
										}}
										on:drop={async (e) => {
											const { type, id, item } = e.detail;

											if (type === 'chat') {
												let chat = await getChatById(localStorage.token, id).catch((error) => {
													return null;
												});
												if (!chat && item) {
													if (!canImportChats) {
														toast.error($i18n.t('Access prohibited'));
														return;
													}

													chat = await importChats(localStorage.token, [
														{
															chat: item.chat,
															meta: item?.meta ?? {},
															pinned: false,
															folder_id: null,
															created_at: item?.created_at ?? null,
															updated_at: item?.updated_at ?? null
														}
													]);
												}

												if (chat) {
													console.log(chat);
													if (chat.folder_id) {
														const res = await updateChatFolderIdById(
															localStorage.token,
															chat.id,
															null
														).catch((error) => {
															toast.error(`${error}`);
															return null;
														});

														if (res) {
															chat = res;
														}
													}

													if (!chat.pinned) {
														const res = await toggleChatPinnedStatusById(
															localStorage.token,
															chat.id
														);
													}

													initChatList();
												}
											}
										}}
										name={$i18n.t('Pinned')}
									>
										<div
											class="ml-3 pl-1 mt-[0.0625rem] flex flex-col overflow-y-auto scrollbar-hidden border-s border-gray-100 dark:border-gray-900 text-gray-700 dark:text-gray-300"
											role="list"
										>
											{#each $pinnedChats as chat, idx (`pinned-chat-${chat?.id ?? idx}`)}
												<div role="listitem">
													<ChatItem
														className=""
														id={chat.id}
														title={chat.title}
														createdAt={chat.created_at}
														updatedAt={chat.updated_at}
														lastReadAt={chat.last_read_at}
														active={chat.active ?? false}
														pendingApproval={chat.pending_approval ?? false}
														{shiftKey}
														selected={selectedChatId === chat.id}
														on:select={() => {
															selectedChatId = chat.id;
														}}
														on:unselect={() => {
															selectedChatId = null;
														}}
														on:change={async () => {
															initChatList();
														}}
														onReadStateChange={applyChatReadState}
														on:tag={(e) => {
															const { type, name } = e.detail;
															tagEventHandler(type, name, chat.id);
														}}
													/>
												</div>
											{/each}
										</div>
									</Folder>
								</div>
							</div>
						{/if}

						<div class=" flex-1 flex flex-col overflow-y-auto scrollbar-hidden">
							<div class="pt-1.5">
								{#if $chats}
									<div role="list">
										{#each $chats as chat, idx (`chat-${chat?.id ?? idx}`)}
											<div role="listitem">
												{#if idx === 0 || (idx > 0 && chat.time_range !== $chats[idx - 1].time_range)}
													<h3
														class="w-full pl-2.5 text-xs text-gray-500 dark:text-gray-500 font-normal {idx ===
														0
															? ''
															: 'pt-4'} pb-1"
													>
														{$i18n.t(chat.time_range)}
														<!-- localisation keys for time_range to be recognized from the i18next parser (so they don't get automatically removed):
							{$i18n.t('Today')}
							{$i18n.t('Yesterday')}
							{$i18n.t('Previous 7 days')}
							{$i18n.t('Previous 30 days')}
							{$i18n.t('January')}
							{$i18n.t('February')}
							{$i18n.t('March')}
							{$i18n.t('April')}
							{$i18n.t('May')}
							{$i18n.t('June')}
							{$i18n.t('July')}
							{$i18n.t('August')}
							{$i18n.t('September')}
							{$i18n.t('October')}
							{$i18n.t('November')}
							{$i18n.t('December')}
							-->
													</h3>
												{/if}

												<ChatItem
													className=""
													id={chat.id}
													title={chat.title}
													createdAt={chat.created_at}
													updatedAt={chat.updated_at}
													lastReadAt={chat.last_read_at}
													active={chat.active ?? false}
													pendingApproval={chat.pending_approval ?? false}
													{shiftKey}
													selected={selectedChatId === chat.id}
													on:select={() => {
														selectedChatId = chat.id;
													}}
													on:unselect={() => {
														selectedChatId = null;
													}}
													on:change={async () => {
														initChatList();
													}}
													onReadStateChange={applyChatReadState}
													on:tag={(e) => {
														const { type, name } = e.detail;
														tagEventHandler(type, name, chat.id);
													}}
												/>
											</div>
										{/each}
									</div>

									{#if chatListReady && !allChatsLoaded}
										<Loader
											on:visible={(e) => {
												if (!chatListLoading) {
													loadMoreChats();
												}
											}}
										>
											<div
												class="w-full flex justify-center py-1 text-xs animate-pulse items-center gap-2"
											>
												<Spinner className=" size-4" />
												<div class=" ">{$i18n.t('Loading...')}</div>
											</div>
										</Loader>
									{/if}
								{:else}
									<div
										class="w-full flex justify-center py-1 text-xs animate-pulse items-center gap-2"
									>
										<Spinner className=" size-4" />
										<div class=" ">{$i18n.t('Loading...')}</div>
									</div>
								{/if}
							</div>
						</div>
					</SidebarSection>
				</div>

				<div class="px-1 pt-1 pb-1.5 sticky bottom-0 z-10 -mt-2 sidebar">
					{#if !inboxOpened && $selectedChatIds.size > 0}
						<div
							class="flex items-center justify-between gap-1 px-2 py-0.5 text-[0.6875rem] text-gray-500 dark:text-gray-400"
							aria-busy={$selectionBusy}
						>
							<span role="status"
								>{$i18n.t('{{count}} selected', { count: $selectedChatIds.size })}</span
							>
							<div class="flex items-center gap-0.5">
								{#if $visibleControls['chat.archive']}
									<Tooltip content={$i18n.t('Archive')}>
										<button
											type="button"
											aria-label={$i18n.t('Archive selected chats')}
											disabled={$selectionBusy}
											class="flex size-6 items-center justify-center rounded-md hover:bg-gray-100 hover:text-gray-900 dark:hover:bg-gray-900 dark:hover:text-gray-100 disabled:opacity-40"
											on:click={() => applySelectedChatAction('archive', [...$selectedChatIds])}
										>
											<ArchiveBoxIcon className="size-3.5" strokeWidth="1.7" />
										</button>
									</Tooltip>
								{/if}
								{#if canDeleteChats}
									<Tooltip content={$i18n.t('Delete')}>
										<button
											type="button"
											aria-label={$i18n.t('Delete selected chats')}
											disabled={$selectionBusy}
											class="flex size-6 items-center justify-center rounded-md hover:bg-gray-100 hover:text-gray-900 dark:hover:bg-gray-900 dark:hover:text-gray-100 disabled:opacity-40"
											on:click={() => {
												deleteSelectedIds = [...$selectedChatIds];
												showDeleteSelectedConfirm = true;
											}}
										>
											<GarbageBinIcon className="size-3.5" strokeWidth="1.7" />
										</button>
									</Tooltip>
								{/if}
								<Tooltip content={$i18n.t('Clear selection')}>
									<button
										type="button"
										disabled={$selectionBusy}
										class="flex h-6 items-center justify-center rounded-md hover:text-gray-900 dark:hover:text-gray-100 disabled:opacity-40 text-gray-500 dark:text-gray-400 px-0"
										aria-label={$i18n.t('Clear selection')}
										on:click={chatSelection.clear}
									>
										<XMarkIcon className="size-3.5" strokeWidth="1.7" />
									</button>
								</Tooltip>
							</div>
						</div>
					{/if}
					<div
						class=" sidebar-bg-gradient-to-t bg-linear-to-t from-gray-50 dark:from-gray-950 to-transparent from-50% pointer-events-none absolute inset-0 -z-10 -mt-6"
					></div>
					<div class="flex flex-col">
						{#if $user !== undefined && $user !== null}
							<UserMenu
								role={$user?.role}
								profile={$config?.features?.enable_user_status ?? true}
								className="w-[calc(var(--sidebar-width)-1rem)]"
							>
								<button
									type="button"
									class=" flex items-center rounded-xl py-1.5 px-1.5 w-full hover:bg-gray-100 dark:hover:bg-gray-900 transition"
								>
									<div class=" self-center mr-3 relative flex-shrink-0">
										<img
											src={$user?.profile_image_url?.startsWith('data:')
												? $user.profile_image_url
												: `${WEBUI_API_BASE_URL}/users/${$user?.id}/profile/image`}
											on:error={(e) => {
												const img = e.currentTarget as HTMLImageElement;
												if (!img.dataset.fallback) {
													img.dataset.fallback = '1';
													img.src = '/user.png';
												}
											}}
											class="size-5.5 object-cover rounded-full"
											alt={$i18n.t('Open User Profile Menu')}
											aria-label={$i18n.t('Open User Profile Menu')}
										/>

										{#if $config?.features?.enable_user_status}
											<div class="absolute -bottom-0.5 -right-0.5">
												<span class="relative flex size-2.5">
													<span
														class="relative inline-flex size-2.5 rounded-full {true
															? 'bg-green-500'
															: 'bg-gray-300 dark:bg-gray-700'} border-2 border-white dark:border-gray-900"
													></span>
												</span>
											</div>
										{/if}
									</div>
									<div class=" self-center font-normal truncate">{$user?.name}</div>
								</button>
							</UserMenu>
						{/if}
					</div>
				</div>
			</div>
		</div>

		{#if !$mobile && visible}
			<div
				class="relative flex items-center justify-center group border-r border-gray-50 dark:border-gray-850/30 hover:border-gray-200 dark:hover:border-gray-800 transition z-20 bg-transparent p-0 appearance-none"
				id="sidebar-resizer"
				on:pointerdown={resizeStartHandler}
				on:keydown={resizeKeyHandler}
				role="separator"
				tabindex="0"
				aria-label={$i18n.t('Resize panel')}
				aria-orientation="vertical"
				aria-valuenow={$sidebarWidth}
				aria-valuemin={MIN_WIDTH}
				aria-valuemax={MAX_WIDTH}
			>
				<div
					class=" absolute -left-1.5 -right-1.5 -top-0 -bottom-0 z-20 cursor-col-resize bg-transparent"
					style="touch-action: none;"
				></div>
			</div>
		{/if}
	{/if}
</MobileSwipePanel>

<style>
	@media (max-width: 767px) {
		#sidebar {
			will-change: transform;
			touch-action: pan-y;
		}
	}
</style>
