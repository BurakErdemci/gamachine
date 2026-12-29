"use client";

import { createContext, useContext, useEffect, useLayoutEffect, useRef, useCallback, useTransition, useMemo, useImperativeHandle } from "react";
import { useState } from "react";
import { cn } from "@/lib/utils";
import {
    FileUp,
    XIcon,
    Square,
    Sparkles,
} from "lucide-react";
import { motion, AnimatePresence } from "framer-motion";
import * as React from "react"
import { SkillsGallery, CommandMeta } from "../home/SkillsGallery";
import { ZoomableImage } from "../home/ZoomableImage";
import { calm } from '../../lib/motion';
import { launch } from '../../lib/sendMotion';
import { useLang } from "../../lib/i18n";
import { useVoiceInput, formatElapsed } from "../../hooks/home/useVoiceInput";
import type { Conversation } from "../home/types";
import { mentionQueryAt, mentionTargets, findMentions, mentionLabel } from "../../lib/chatMentions";
import { chipLabel, dismissBrowserChip, noteNumber, useBrowserChips } from "../../lib/browserNotes";
import { isWindowCommand, type Withdrawn } from '../../hooks/home/useTurnQueue';
import { isRemotePage, UPLOAD_TOTAL_MAX } from "../../lib/remote/transport";
import { phoneChatSizeError, serializeChatRequest, type PhoneChatSizeError } from "../../lib/chatRequest";
import type { UserFileAttachment } from "../../hooks/home/useChat";

interface UseAutoResizeTextareaProps {
    minHeight: number;
    maxHeight?: number;
}

function useAutoResizeTextarea({
    minHeight,
    maxHeight,
}: UseAutoResizeTextareaProps) {
    const textareaRef = useRef<HTMLTextAreaElement>(null);

    const adjustHeight = useCallback(
        (reset?: boolean) => {
            const textarea = textareaRef.current;
            if (!textarea) return;

            if (reset) {
                textarea.style.height = `${minHeight}px`;
                return;
            }

            textarea.style.height = `${minHeight}px`;
            const newHeight = Math.max(
                minHeight,
                Math.min(
                    textarea.scrollHeight,
                    maxHeight ?? Number.POSITIVE_INFINITY
                )
            );

            textarea.style.height = `${newHeight}px`;
            // Scroll inside only past the maximum height: a one-line box must not show a bar,
            // and a long text must stay reachable (it was locked out when this was `hidden`).
            textarea.style.overflowY = maxHeight != null && textarea.scrollHeight > maxHeight ? "auto" : "hidden";
        },
        [minHeight, maxHeight]
    );

    useEffect(() => {
        const textarea = textareaRef.current;
        if (textarea) {
            textarea.style.height = `${minHeight}px`;
        }
    }, [minHeight]);

    useEffect(() => {
        const handleResize = () => adjustHeight();
        window.addEventListener("resize", handleResize);
        return () => window.removeEventListener("resize", handleResize);
    }, [adjustHeight]);

    return { textareaRef, adjustHeight };
}

interface CommandSuggestion {
    icon: React.ReactNode;
    label: string;
    description: string;
    prefix: string;
    isSkill?: boolean;  // backend 'skills' listesinde mi (palette'te rozet için)
    /** Enter on this pick runs it at once instead of completing it into the box (the guide). */
    runs?: boolean;
}


type ComposerAttachment = {
    name: string;
    data: string;
    type: 'image' | 'file' | 'video';
    path?: string;
    url?: string;
    size?: number;
    source?: 'sidebar';
    pendingRead?: Promise<string | undefined>;
};

/** A half-written message: the text and the attachments waiting to go with it. */
export interface ComposerDraft { text: string; attachments: ComposerAttachment[] }

/** Mirrors ChatRequest.videos max_length in Backend/app/schemas.py; a longer send fails with HTTP 422. */
const MAX_VIDEOS = 5;
/** Mirrors ChatRequest.files max_length and per-file size limit in Backend/app/schemas.py. */
const MAX_FILES = 10;
const MAX_FILE_BYTES = 30 * 1024 * 1024;
/**
 * Phone web remote streams /chat-stream through RemoteTransport.upload (UPLOAD_TOTAL_MAX = 32 MiB
 * in lib/remote/transport.ts and Backend/app/remote/ui_dispatch.py). Base64 data-URI encoding
 * expands raw bytes by ~4/3 plus JSON/message overhead, so 20 MiB raw stays within 32 MiB.
 */
const MAX_PHONE_FILES_BYTES = 20 * 1024 * 1024;

type FileErrorKey =
    | 'composer.fileLimit'
    | 'composer.fileTooLarge'
    | 'composer.filePhoneLimit'
    | PhoneChatSizeError
    | 'composer.fileReadError';

/** Keeps at most MAX_VIDEOS video attachments (first ones win); other attachments pass through untouched. */
function capVideos(list: ComposerAttachment[]): { list: ComposerAttachment[]; cut: boolean } {
    let seen = 0;
    const kept = list.filter(a => a.type !== 'video' || ++seen <= MAX_VIDEOS);
    return { list: kept, cut: kept.length < list.length };
}

export const ComposerDraftContext = createContext<Map<string, ComposerDraft> | null>(null);

export interface ComposerPickers {
    pickImage: () => void;
    pickVideo: () => void;
    /** Rewrites the draft from what the box really holds; typing never reaches the parent's copy. */
    editDraft: (update: (current: string) => string) => void;
}

export function AnimatedChatInput({
    value,
    setValue,
    onSendMessage,
    onCommand,
    onStop,
    isLoading,
    // Varsayılanlar yalnız SON ÇARE: çağrı yerleri metni i18n'den geçiriyor.
    // Eskiden burada "Ask zap a question..." yazıyordu — başka bir ürünün
    // şablonundan kalmış bir metin, ve kullanıcının ilk yazacağı yerde duruyordu.
    placeholder = "Type a message...",
    shortPlaceholder,
    className,
    disabled = false,
    disabledPlaceholder = "Unavailable",
    slashCommands = [],
    skills = [],
    commandMeta = [],
    galleryProvider = 'claude',
    // Backend base URL. Empty until `useAppInitialization` resolves it; the mic
    // button stays disabled while it is.
    api = '',
    chats = [],
    currentChatId = null,
    onTakeBack,
    pickersRef,
}: {
    value: string;
    setValue: (val: string) => void;
    onSendMessage: (val: string, images?: string[], videos?: any[], files?: UserFileAttachment[], priority?: 'now') => void | Promise<void | false | PhoneChatSizeError>;
    onCommand?: (cmd: string) => boolean;
    onStop?: () => void;
    isLoading: boolean;
    placeholder?: string;
    /** The mockup's short placeholder for the narrow chat strip (<= 520 px). */
    shortPlaceholder?: string;
    className?: string;
    disabled?: boolean;
    disabledPlaceholder?: string;
    slashCommands?: string[];  // backend'den gelen Claude Code slash komutları (isimler, '/'siz)
    skills?: string[];         // slash komutlarının skill olan alt kümesi (rozet için)
    commandMeta?: CommandMeta[];  // {name, description, argumentHint, insert?} — Skills galerisi için
    galleryProvider?: string;     // 'claude' | 'codex' | 'agy' — galeri gösterim/insert davranışı
    api?: string;
    chats?: Conversation[];       // the `@` menu's targets (the user's chats and branches)
    currentChatId?: number | null;
    onTakeBack?: () => Promise<Withdrawn[]>;
    /** The attach and video pickers, for the strip's "Add & chat" menu (the video button lives only there). */
    pickersRef?: React.Ref<ComposerPickers>;
}) {
    // Typing state is INTERNAL — does not propagate to parent on every keystroke.
    const localDrafts = useRef(new Map<string, ComposerDraft>());
    const drafts = useContext(ComposerDraftContext) ?? (onTakeBack ? localDrafts.current : null);
    const takingBack = useRef(false);
    const draftKey = String(currentChatId ?? 'new');
    // With a draft store the box starts from its chat's own draft: the shared `value` may hold text
    // set from another chat (a mention, a skill, dictation).
    const [internalValue, setInternalValue] = useState(() => drafts ? drafts.get(draftKey)?.text ?? '' : value);
    // Restored server drafts can exceed a single send's video limit.
    const loadAttachments = (key: string) => {
        const list = drafts?.get(key)?.attachments ?? [];
        return onTakeBack ? { list, cut: false } : capVideos(list);
    };
    const initialDraft = useRef<{ list: ComposerAttachment[]; cut: boolean } | null>(null);
    if (!initialDraft.current) initialDraft.current = loadAttachments(draftKey);
    const [attachments, setAttachments] = useState<ComposerAttachment[]>(() => initialDraft.current!.list);
    const pendingSends = useRef(new Set<string>());
    const latestDraft = useRef({ draftKey, text: internalValue, attachments });
    latestDraft.current = { draftKey, text: internalValue, attachments };
    const { t, lang } = useLang();
    const chips = useBrowserChips(currentChatId);
    const [activeSuggestion, setActiveSuggestion] = useState<number>(-1);
    const [showCommandPalette, setShowCommandPalette] = useState(false);
    // Mockup `.composer textarea`: one line tall (36 px) growing to 160 px.
    const { textareaRef, adjustHeight } = useAutoResizeTextarea({
        minHeight: 36,
        maxHeight: 160,
    });
    const inputId = React.useId();
    // The chat strip rule (mockup `@container stage (max-width: 520px)`): measured on the stage,
    // because the placeholder is text, which a container query cannot swap.
    const hostRef = useRef<HTMLDivElement>(null);
    const [narrow, setNarrow] = useState(false);
    useEffect(() => {
        const host = hostRef.current;
        const stage = (host?.closest('.stage') as HTMLElement | null) ?? host;
        if (!stage || typeof ResizeObserver === 'undefined') return;
        const ro = new ResizeObserver(() => setNarrow(stage.getBoundingClientRect().width <= 520));
        ro.observe(stage);
        return () => ro.disconnect();
    }, []);
    const [inputFocused, setInputFocused] = useState(false);
    const [showSkillsGallery, setShowSkillsGallery] = useState(false);
    const commandPaletteRef = useRef<HTMLDivElement>(null);
    const galleryRef = useRef<HTMLDivElement>(null);
    const fileInputRef = useRef<HTMLInputElement>(null);

    // setTimeout(0) callbacks scheduled below (caret/scroll work that has to
    // run after React commits the value) had no cleanup, so unmounting the
    // composer mid-dictation left them scheduled; they later ran against a
    // detached textarea ref (audit finding, 3 Sep 2026 — harmless in effect,
    // since every access below is null-guarded, but not free to leave
    // scheduled). `scheduleDeferred` tracks each one so unmount can cancel it.
    // Declared HERE, ahead of every caller: two of them (`handleSelectCommand`,
    // `insertAtCaret`) used to schedule with a raw `setTimeout` that bypassed
    // this Set entirely (verification round, 3 Sep 2026) — `insertAtCaret`'s
    // own `useCallback` dependency array needs `scheduleDeferred` to already
    // exist at the point THAT line runs, which is why this cannot sit further
    // down the way the two dictation-only callers below do it (their reference
    // is only inside a closure body, evaluated later, not in a deps array
    // evaluated immediately at render time).
    const pendingTimersRef = useRef<Set<ReturnType<typeof setTimeout>>>(new Set());
    const scheduleDeferred = useCallback((fn: () => void) => {
        const id = setTimeout(() => { pendingTimersRef.current.delete(id); fn(); }, 0);
        pendingTimersRef.current.add(id);
    }, []);
    useEffect(() => () => {
        pendingTimersRef.current.forEach((id) => clearTimeout(id));
        pendingTimersRef.current.clear();
    }, []);

    // Galeriden seçim: hazır metin (Claude: '/<isim> '; Codex: skill defaultPrompt'u)
    // girdiye yazılır, kullanıcı (gerekirse düzenleyip) Enter'a basar — yıkıcı komutların
    // kazara tetiklenmemesi için otomatik GÖNDERİLMEZ.
    const handleSelectCommand = (insertText: string) => {
        setInternalValue(insertText);
        setValue(insertText);
        setShowSkillsGallery(false);
        setShowCommandPalette(false);
        // `scheduleDeferred`, not a raw `setTimeout`: this one bypassed the
        // unmount-cleared timer Set (verification round, 3 Sep 2026,
        // `uncancelled-composer-callback`) and could still run its callback
        // against a detached textarea ref after the composer unmounted.
        // Referencing it here is safe though it is declared further down in
        // this component — the callback only ever runs later, by which point
        // the render that defines it has already completed.
        scheduleDeferred(() => { textareaRef.current?.focus(); adjustHeight(); });
    };

    // ——— Voice dictation ———
    //
    // The microphone is driven from here, NOT from ChatPanel: what is being
    // typed lives in `internalValue`, and text pushed in from outside through
    // `setValue` would overwrite the textarea (see the sync effect below).
    // Inserting at the caret is the job of the only place that sees the text —
    // `handleSelectCommand` is here for the same reason.
    const insertAtCaret = useCallback((text: string) => {
        const ta = textareaRef.current;
        const base = ta ? ta.value : internalValue;
        const start = ta && ta.selectionStart != null ? ta.selectionStart : base.length;
        const end = ta && ta.selectionEnd != null ? ta.selectionEnd : start;
        const before = base.slice(0, start);
        const after = base.slice(end);
        // Separate with a single space — but add no separator at the start of
        // the line or right after existing whitespace: prefixing every dictated
        // piece would start the text with a space when speaking into an empty box.
        const separator = before.length > 0 && !/\s$/.test(before) ? ' ' : '';
        const inserted = separator + text;
        const next = before + inserted + after;
        setInternalValue(next);
        setValue(next);
        const caret = before.length + inserted.length;
        // `scheduleDeferred`, not a raw `setTimeout` (same reason as
        // `handleSelectCommand` above): the caret has to move AFTER React has
        // written the value, otherwise the controlled textarea's re-render
        // throws the selection to the end, but the callback still needs to be
        // cancellable if the composer unmounts first.
        scheduleDeferred(() => {
            const el = textareaRef.current;
            if (el) { el.focus(); el.setSelectionRange(caret, caret); }
            adjustHeight();
        });
    }, [internalValue, setValue, adjustHeight, scheduleDeferred]);

    // ——— Live dictation ———
    //
    // While the microphone is on, the composer owns a RANGE of the text — the
    // interim range — that is rewritten from scratch on every partial result.
    // Rewriting a range rather than appending is what makes the recogniser's
    // corrections visible: every live update re-decodes the whole recording
    // and may change words it already showed, so text that was merely
    // appended would keep the wrong guess on screen forever.
    // The final text replaces the range too, and nothing is sent: the user
    // presses Enter themselves.
    //
    // `base` is the text WITHOUT anything dictated, i.e. the string the interim
    // is spliced into; `original` is what the box held before recording, kept
    // so a cancel or a failure can put it back exactly.
    const dictationRef = useRef<{ anchor: number; end: number; base: string; original: string } | null>(null);

    // True once a dictation ends by error or cancel and no final has claimed it
    // yet. `handleFinalText` reads this to tell "a final arrived after this
    // dictation was aborted" apart from "no dictation was ever armed" — both
    // present as `dictationRef.current === null`, and treating them the same
    // let a final that arrived after an error insert its text into a box the
    // error had already restored (audit finding, 3 Sep 2026).
    const abortedDictationRef = useRef(false);

    /** Splice `text` into the interim range. Returns the caret position after it. */
    const applyInterim = useCallback((text: string): number | null => {
        const d = dictationRef.current;
        if (!d) return null;
        const before = d.base.slice(0, d.anchor);
        const after = d.base.slice(d.anchor);
        // Same rule as a one-shot insert: no separator at the start of the line
        // or right after existing whitespace.
        const separator = d.anchor > 0 && !/\s$/.test(before) ? ' ' : '';
        const inserted = text ? separator + text : '';
        d.end = d.anchor + inserted.length;
        const next = before + inserted + after;
        setInternalValue(next);
        setValue(next);
        return d.end;
    }, [setValue]);

    /** Hand the box back to the keyboard, optionally undoing the dictation. */
    const endDictation = useCallback((restore: boolean) => {
        const d = dictationRef.current;
        if (!d) return;
        dictationRef.current = null;
        abortedDictationRef.current = true;
        if (restore) { setInternalValue(d.original); setValue(d.original); }
        scheduleDeferred(() => { textareaRef.current?.focus(); adjustHeight(); });
    }, [setValue, adjustHeight, scheduleDeferred]);

    /**
     * The final transcript.
     *
     * Falls back to `insertAtCaret` when no range is armed AND no dictation was
     * just aborted: the hook can still deliver text from a recording that was
     * never started through the button (and that path is what the one-shot
     * insertion tests measure). A final that arrives after THIS composer's own
     * dictation was aborted is a stray — the error already restored the box,
     * and inserting the late text on top of that would look like the error
     * never happened. It is dropped once, not treated as a fresh one-shot.
     */
    const handleFinalText = useCallback((text: string) => {
        if (!dictationRef.current) {
            if (abortedDictationRef.current) { abortedDictationRef.current = false; return; }
            insertAtCaret(text);
            return;
        }
        const caret = applyInterim(text);
        dictationRef.current = null;
        scheduleDeferred(() => {
            const el = textareaRef.current;
            if (el) { el.focus(); if (caret != null) el.setSelectionRange(caret, caret); }
            adjustHeight();
        });
    }, [insertAtCaret, applyInterim, adjustHeight, scheduleDeferred]);

    // The interface language is only a hint: the backend detects the spoken
    // language itself on a GPU, and on a CPU-only machine when the user turned
    // "detect language" on in Settings (owner decision, 28 Sep 2026).
    const voice = useVoiceInput({ api, lang, onText: handleFinalText });

    /** Dictation owns the textarea while it runs — see `readOnly` below. */
    const dictating = voice.state === 'recording' || voice.state === 'transcribing';

    // A voice error and the state committing back to 'idle' land in the SAME
    // render, but `endDictation(true)` — which restores the pre-recording
    // text and clears `dictationRef` — runs afterward, in a passive effect.
    // `dictating` alone therefore went false one render before the interim
    // text was actually gone, and Send's `!dictating` check briefly allowed
    // submitting it (verification round, 3 Sep 2026, `transcribing-send-allowed`).
    // Reading the ref during render is safe here: it is a plain data ref this
    // component itself owns, not a DOM node awaiting commit.
    const sendBlockedByDictation = dictating || (Boolean(voice.error) && dictationRef.current !== null);

    // Every partial replaces the interim range in place.
    useEffect(() => {
        if (voice.state !== 'recording' || !dictationRef.current) return;
        const caret = applyInterim(voice.partialText);
        // setTimeout(0) for the same reason as the one-shot insert: the caret
        // can only be moved after React has written the value, or the
        // controlled textarea's re-render throws the selection to the end.
        scheduleDeferred(() => {
            const el = textareaRef.current;
            if (el && caret != null) {
                el.setSelectionRange(caret, caret);
                // A long dictation grows past the visible box; without this the
                // words being spoken scroll out of sight.
                el.scrollTop = el.scrollHeight;
            }
            adjustHeight();
        });
    }, [voice.partialText, voice.state, applyInterim, adjustHeight, scheduleDeferred]);

    // A failure means the interim text is not going to be confirmed by
    // anything, so it must not be left in the box looking like input.
    useEffect(() => {
        if (voice.error) endDictation(true);
    }, [voice.error, endDictation]);
    // Empty `api` means the backend address has not been resolved yet, so there
    // is nothing to post to.
    const micBlocked = !api || disabled;

    const handleMicClick = () => {
        voice.clearError();  // a previous error clears on the next attempt
        if (voice.state === 'recording') { void voice.stop(); return; }
        if (voice.state !== 'idle') return;
        const ta = textareaRef.current;
        const original = ta ? ta.value : internalValue;
        const start = ta && ta.selectionStart != null ? ta.selectionStart : original.length;
        const end = ta && ta.selectionEnd != null ? ta.selectionEnd : start;
        // A selection is REPLACED by what is dictated — the same thing typing
        // would do to it. The untouched original is kept for the restore paths.
        const base = original.slice(0, start) + original.slice(end);
        dictationRef.current = { anchor: start, end: start, base, original };
        // A stray final from an EARLIER aborted dictation must not be dropped
        // silently if it lands during THIS one instead — that final would
        // never reach here anyway (it belongs to a different `dictationRef`
        // than the one this run is about to build), but clearing the flag
        // keeps it from swallowing a genuine future no-button final by mistake.
        abortedDictationRef.current = false;
        if (base !== original) { setInternalValue(base); setValue(base); }
        void voice.start();
    };

    /** Escape, or anything else that means "forget this recording". */
    const cancelDictation = () => {
        voice.cancel();
        endDictation(true);
    };

    // Videos held right now; bumped synchronously so a multi-file drop or pick counts each file.
    const videoCountRef = useRef(0);
    videoCountRef.current = attachments.filter(a => a.type === 'video').length;
    // Set when videos were dropped for the limit; the note leaves as soon as the count falls below it.
    const [videoCapNotice, setVideoCapNotice] = useState(() => initialDraft.current!.cut);
    useEffect(() => {
        if (videoCountRef.current < MAX_VIDEOS) setVideoCapNotice(false);
    }, [attachments]);
    // Files held right now (excluding sidebar drags, which inline via [File Attached: path]);
    // bumped synchronously so multi-file drops/pastes count each file.
    const userFiles = attachments.filter(a => a.type === 'file' && a.source !== 'sidebar');
    const fileCountRef = useRef(0);
    fileCountRef.current = userFiles.length;
    const phoneFileBytesRef = useRef(0);
    phoneFileBytesRef.current = userFiles.reduce((sum, a) => sum + (a.size ?? 0), 0);
    const videosOverLimit = videoCountRef.current > MAX_VIDEOS;
    const filesOverLimit = userFiles.length > MAX_FILES;
    const hasPendingRead = attachments.some(a => a.pendingRead);
    const [fileError, setFileError] = useState<FileErrorKey | null>(null);
    const visibleFileError = videosOverLimit ? 'composer.videoRemoveOverLimit' : filesOverLimit ? 'composer.fileRemoveOverLimit' : fileError;
    useEffect(() => {
        if (fileError === 'composer.fileLimit' && fileCountRef.current < MAX_FILES) {
            setFileError(null);
        }
    }, [attachments, fileError]);
    useEffect(() => {
        let active = true;
        for (const attachment of attachments) {
            const read = attachment.pendingRead;
            if (!read) continue;
            void read.then(data => {
                if (!active) return;
                if (data) {
                    setAttachments(prev => prev.map(a =>
                        a.pendingRead === read ? { ...a, data, pendingRead: undefined } : a));
                } else {
                    setAttachments(prev => prev.filter(a => a.pendingRead !== read));
                    setFileError('composer.fileReadError');
                }
            });
        }
        return () => { active = false; };
    }, [attachments]);
    const draftKeyRef = useRef(draftKey);
    draftKeyRef.current = draftKey;

    /** Adds path videos up to MAX_VIDEOS; anything beyond is dropped with a visible note. */
    const addVideos = (items: { name: string; path: string }[]) => {
        const room = Math.max(0, MAX_VIDEOS - videoCountRef.current);
        const accepted = items.slice(0, room);
        videoCountRef.current += accepted.length;
        if (accepted.length < items.length) setVideoCapNotice(true);
        if (accepted.length > 0) {
            // Same shape for drop and picker: the path is sent, never the bytes.
            setAttachments(prev => [...prev, ...accepted.map(v => ({
                name: v.name, data: '', type: 'video' as const, path: v.path,
            }))]);
        }
    };

    const addBrowserFile = (file: File, type: 'image' | 'file') => {
        const pendingRead = new Promise<string | undefined>(resolve => {
            const reader = new FileReader();
            reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : undefined);
            reader.onerror = reader.onabort = () => resolve(undefined);
            try { reader.readAsDataURL(file); } catch { resolve(undefined); }
        });
        setAttachments(prev => [...prev, { name: file.name, data: '', type, size: file.size, pendingRead }]);
    };

    const processFile = (file: File) => {
        // Copy of the "Video" filter in main/background.ts (open-video-dialog); that file is main-process and cannot import this one.
        const isVideo = file.type.startsWith('video/')
            || /\.(mp4|mov|mkv|webm|avi|m4v)$/i.test(file.name);
        const videoPath = isVideo ? (window as any).ipc?.pathForFile?.(file) : '';
        if (videoPath) {
            addVideos([{ name: file.name, path: videoPath }]);
        } else if (file.type.startsWith('image/')) {
            addBrowserFile(file, 'image');
        } else {
            if (fileCountRef.current >= MAX_FILES) {
                setFileError('composer.fileLimit');
                return;
            }
            const onPhone = isRemotePage();
            const size = typeof file.size === 'number' ? file.size : 0;
            if (onPhone) {
                if (size > MAX_PHONE_FILES_BYTES || phoneFileBytesRef.current + size > MAX_PHONE_FILES_BYTES) {
                    setFileError('composer.filePhoneLimit');
                    return;
                }
            } else if (size > MAX_FILE_BYTES) {
                setFileError('composer.fileTooLarge');
                return;
            }
            const filePath = !onPhone ? ((window as any).ipc?.pathForFile?.(file) || '') : '';
            fileCountRef.current += 1;
            phoneFileBytesRef.current += size;
            if (filePath) {
                setAttachments(prev => [...prev, { name: file.name, data: '', type: 'file', path: filePath, size }]);
            } else {
                addBrowserFile(file, 'file');
            }
        }
    };

    const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
        const files = Array.from(e.target.files || []);
        if (files.length > 0) setFileError(null);
        files.forEach(processFile);
        if (fileInputRef.current) fileInputRef.current.value = '';
    };

    // Video YEREL dosya: Electron 34'te File.path kaldırıldı → main-process dialog
    // mutlak yolu doğrudan döndürür (base64 YOK — video büyük).
    const pickVideoFile = async () => {
        const ipc = (window as any).ipc;
        if (!ipc) return;
        const startedIn = draftKeyRef.current;
        const picked = await ipc.invoke('open-video-dialog');  // [{path, name}] | null
        // The dialog is modal-less on the renderer side: the user may have switched chat meanwhile.
        if (draftKeyRef.current !== startedIn) return;
        if (picked && picked.length) {
            addVideos(picked.map((v: any) => ({ name: v.name, path: v.path })));
        }
    };

    useImperativeHandle(pickersRef, () => ({
        pickImage: () => fileInputRef.current?.click(),
        pickVideo: () => { void pickVideoFile(); },
        editDraft: (update) => {
            const next = update(textareaRef.current?.value ?? internalValue);
            setInternalValue(next);
            setValue(next);
            scheduleDeferred(() => {
                const el = textareaRef.current;
                if (el) { el.focus(); el.setSelectionRange(next.length, next.length); }
            });
        },
    }));

    const handlePaste = (e: React.ClipboardEvent) => {
        const items = Array.from(e.clipboardData?.items || []);
        const itemFiles = items
            .filter(item => item.kind === 'file')
            .map(item => item.getAsFile())
            .filter((f): f is File => Boolean(f));
        const files = itemFiles.length > 0 ? itemFiles : Array.from(e.clipboardData?.files || []);
        if (files.length > 0) {
            const hasText = e.clipboardData.getData?.('text/plain')
                || items.some(item => item.kind === 'string' && item.type === 'text/plain');
            if (!hasText) e.preventDefault();
            setFileError(null);
            files.forEach(processFile);
        }
    };

    const handleDrop = (e: React.DragEvent) => {
        e.preventDefault();
        
        // 1. Internal File Drop (from Sidebar)
        // ⚠️ `useFileSystem.ts`'teki `setData` ile BİREBİR eşleşmek zorunda; ayrışırsa
        // dosya sürükleme sessizce çalışmaz hale gelir (aynı oturum içi, sürüm riski yok).
        const internalData = e.dataTransfer.getData('application/x-gamachine-file');
        if (internalData) {
            try {
                const entry = JSON.parse(internalData);
                if (!entry.isDirectory) {
                    // Add as attachment immediately
                    setAttachments(prev => {
                        if (prev.some(a => a.path === entry.path && a.source === 'sidebar')) return prev;
                        return [...prev, { name: entry.name, data: '', type: 'file', path: entry.path, source: 'sidebar' }];
                    });
                    return;
                }
            } catch (err) { console.error("Internal drop error:", err); }
        }

        // 2. External File Drop (from OS)
        const files = Array.from(e.dataTransfer.files);
        if (files.length > 0) {
            setFileError(null);
            files.forEach(processFile);
        }
    };

    // Sync internal value when parent resets to '' (after submit)
    const seenValue = useRef(value);
    useEffect(() => {
        // With drafts the first run (and a StrictMode re-run) must not wipe the draft just restored.
        if (drafts && seenValue.current === value) return;
        seenValue.current = value;
        if (value === '' || value !== internalValue) {
            setInternalValue(value);
        }
    }, [value]);
    // The box's draft follows its chat: every change of the text or the attachments is stored under the
    // chat it was made in, whatever its source (typing, a mention, a skill, dictation); a chat change loads the new chat's.
    const loadedKey = useRef(draftKey);
    useEffect(() => {
        if (!drafts || loadedKey.current !== draftKey) return;
        if (internalValue || attachments.length > 0) drafts.set(draftKey, { text: internalValue, attachments }); else drafts.delete(draftKey);
    }, [drafts, draftKey, internalValue, attachments]);
    useEffect(() => {
        if (!drafts || loadedKey.current === draftKey) return;
        loadedKey.current = draftKey;
        setInternalValue(drafts.get(draftKey)?.text ?? '');
        const restored = loadAttachments(draftKey);
        setAttachments(restored.list);
        setVideoCapNotice(restored.cut);
        setFileError(null);
    }, [drafts, draftKey]);
    // Text set from outside (a welcome card, a reset) never passes through onChange, so the box
    // is sized here once React has written it; without this a card's prompt stayed one line high.
    useLayoutEffect(() => { adjustHeight(); }, [internalValue, adjustHeight]);

    // Built-in (app) komutu + backend'den gelen Claude Code slash komutları
    const commandSuggestions: CommandSuggestion[] = useMemo(() => {
        const builtin: CommandSuggestion[] = [
            { icon: <span>🧠</span>, label: 'Compact', description: t('composer.compactDesc'), prefix: '/compact' },
            // The guide (round 12b). Listed under the UI language's name; the page accepts both.
            { icon: <span>?</span>, label: lang === 'tr' ? 'Rehber' : 'Guide', description: t('guide.commandDesc'), prefix: lang === 'tr' ? '/rehber' : '/guide', runs: true },
        ];
        const skillSet = new Set(skills || []);
        const dynamic: CommandSuggestion[] = (slashCommands || []).map(name => ({
            icon: <span>{skillSet.has(name) ? '✨' : '/'}</span>,
            label: name,
            description: '',
            prefix: '/' + name,
            isSkill: skillSet.has(name),
        }));
        return [...builtin, ...dynamic];
    }, [slashCommands, skills, lang]); // eslint-disable-line react-hooks/exhaustive-deps

    // Yazdıkça filtrele: '/' sonrası metin prefix/label içinde geçenler (perf için ilk 50)
    const filteredSuggestions = useMemo(() => {
        if (!internalValue.startsWith('/')) return [];
        const q = internalValue.slice(1).toLowerCase();
        const list = q
            ? commandSuggestions.filter(c =>
                c.prefix.toLowerCase().includes(q) || c.label.toLowerCase().includes(q))
            : commandSuggestions;
        return list.slice(0, 50);
    }, [internalValue, commandSuggestions]);

    useEffect(() => {
        if (internalValue.startsWith('/') && !internalValue.includes(' ') && filteredSuggestions.length > 0) {
            setShowCommandPalette(true);
            setActiveSuggestion(0);
        } else {
            setShowCommandPalette(false);
        }
    }, [internalValue, filteredSuggestions.length]);

    useEffect(() => {
        const handleClickOutside = (event: MouseEvent) => {
            const target = event.target as Node;
            const commandButton = document.querySelector('[data-command-button]');
            if (commandPaletteRef.current && !commandPaletteRef.current.contains(target) && !commandButton?.contains(target)) {
                setShowCommandPalette(false);
            }
            const galleryButton = document.querySelector('[data-gallery-button]');
            if (galleryRef.current && !galleryRef.current.contains(target) && !galleryButton?.contains(target)) {
                setShowSkillsGallery(false);
            }
            if (mentionMenuRef.current && !mentionMenuRef.current.contains(target) && target !== textareaRef.current) {
                setMentionDismissedAt(mentionRef.current?.start ?? null);
            }
        };
        document.addEventListener('mousedown', handleClickOutside);
        return () => document.removeEventListener('mousedown', handleClickOutside);
    }, []);

    // ——— `@` chat mentions ———
    //
    // The caret decides which `@query` is being typed, so it is tracked on
    // every change and selection move. Esc closes the menu for THAT `@` only
    // (keyed by its position); typing a new `@` opens it again.
    const [caret, setCaret] = useState(0);
    const [mentionDismissedAt, setMentionDismissedAt] = useState<number | null>(null);
    const [activeMention, setActiveMention] = useState(0);
    const mentionMenuRef = useRef<HTMLDivElement>(null);
    const mention = useMemo(() => mentionQueryAt(internalValue, caret), [internalValue, caret]);
    const mentionOptions = useMemo(
        () => (mention ? mentionTargets(chats || [], currentChatId ?? null, mention.query) : []),
        [mention, chats, currentChatId]);
    const showMentionMenu = !!mention && mention.start !== mentionDismissedAt
        && mentionOptions.length > 0 && !showCommandPalette && !dictating;
    const mentionRef = useRef(mention);
    mentionRef.current = mention;
    // The textarea keeps `@<id>` (that is what is sent); this line names them.
    const resolvedMentions = useMemo(() => {
        if (!chats?.length || !internalValue.includes('@')) return [];
        const seen = new Set<number>();
        const out: { id: number; label: string }[] = [];
        for (const m of findMentions(internalValue)) {
            if (seen.has(m.id)) continue;
            seen.add(m.id);
            const chat = chats.find(c => c.id === m.id);
            if (chat) out.push({ id: m.id, label: mentionLabel(m.id, chat.title) });
        }
        return out;
    }, [internalValue, chats]);

    useEffect(() => { setActiveMention(0); }, [mention?.start, mention?.query]);
    useEffect(() => { if (!mention) setMentionDismissedAt(null); }, [mention]);
    // Keeps the keyboard's option visible. Scrolls the list box only: the chat
    // view's scrolling belongs to `useAutoScroll` (auto-scroll.test.tsx).
    useEffect(() => {
        if (!showMentionMenu) return;
        const list = mentionMenuRef.current?.querySelector<HTMLElement>('[role="listbox"]');
        const item = list?.querySelector<HTMLElement>('[aria-selected="true"]');
        if (!list || !item) return;
        if (item.offsetTop < list.scrollTop) list.scrollTop = item.offsetTop;
        else if (item.offsetTop + item.offsetHeight > list.scrollTop + list.clientHeight) {
            list.scrollTop = item.offsetTop + item.offsetHeight - list.clientHeight;
        }
    }, [showMentionMenu, activeMention]);

    const syncCaret = (el: HTMLTextAreaElement) => setCaret(el.selectionStart ?? el.value.length);

    const pickMention = (id: number) => {
        const m = mentionRef.current;
        if (!m) return;
        const ta = textareaRef.current;
        const base = ta ? ta.value : internalValue;
        const end = m.start + 1 + m.query.length;
        const rest = base.slice(end);
        // Picked mid-text before a space: reuse it rather than doubling it.
        const inserted = /^\s/.test(rest) ? `@${id}` : `@${id} `;
        const next = base.slice(0, m.start) + inserted + rest;
        const at = m.start + `@${id} `.length;
        setInternalValue(next);
        setValue(next);
        setCaret(at);
        scheduleDeferred(() => {
            const el = textareaRef.current;
            if (el) { el.focus(); el.setSelectionRange(at, at); }
            adjustHeight();
        });
    };

    const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
        // While an IME composes (Turkish/Japanese/Chinese input), Enter, Tab
        // and arrows confirm or move its candidate; acting on them here picked
        // a mention, a command or sent the message mid-word (Codex
        // mentionaudit, 27 Sep 2026). keyCode 229 is what some browsers report
        // instead of isComposing.
        if (e.nativeEvent.isComposing || e.keyCode === 229) return;
        if (showMentionMenu) {
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                setActiveMention(prev => (prev + 1) % mentionOptions.length);
                return;
            }
            if (e.key === 'ArrowUp') {
                e.preventDefault();
                setActiveMention(prev => (prev - 1 + mentionOptions.length) % mentionOptions.length);
                return;
            }
            if ((e.key === 'Enter' && !e.shiftKey) || e.key === 'Tab') {
                e.preventDefault();
                const target = mentionOptions[activeMention] ?? mentionOptions[0];
                if (target) pickMention(target.id);
                return;
            }
            if (e.key === 'Escape') {
                e.preventDefault();
                setMentionDismissedAt(mention!.start);
                return;
            }
        }
        if (sendBlockedByDictation) {
            // The box belongs to dictation while it runs. Escape drops the
            // recording; everything else is ignored — Enter especially, which
            // would otherwise send a half-transcribed sentence.
            if (e.key === 'Escape' && voice.state === 'recording') {
                e.preventDefault();
                cancelDictation();
            }
            return;
        }
        if (showSkillsGallery) {
            if (e.key === 'Escape') { e.preventDefault(); setShowSkillsGallery(false); }
            return;
        }
        if (showCommandPalette) {
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                setActiveSuggestion(prev => prev < filteredSuggestions.length - 1 ? prev + 1 : 0);
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                setActiveSuggestion(prev => prev > 0 ? prev - 1 : filteredSuggestions.length - 1);
            } else if (e.key === 'Tab' || (e.key === 'Enter' && !e.shiftKey)) {
                e.preventDefault();
                if (activeSuggestion >= 0 && filteredSuggestions[activeSuggestion]) {
                    const selectedCommand = filteredSuggestions[activeSuggestion];
                    // An exact command can be submitted even while its suggestion is open.
                    if (isLoading && e.key === 'Enter' && internalValue.trim() === selectedCommand.prefix) {
                        setShowCommandPalette(false);
                        if (!e.repeat) void handleSendMessage(e.ctrlKey || e.metaKey);
                        return;
                    }
                    if (!isLoading && e.key === 'Enter' && selectedCommand.runs && onCommand?.(selectedCommand.prefix)) {
                        setShowCommandPalette(false);
                        setInternalValue('');
                        setValue('');
                        adjustHeight(true);
                        return;
                    }
                    setInternalValue(selectedCommand.prefix + ' ');
                    setShowCommandPalette(false);
                }
            } else if (e.key === 'Escape') {
                e.preventDefault();
                setShowCommandPalette(false);
            }
        } else if (e.key === 'ArrowUp' && onTakeBack && !internalValue && !e.shiftKey && !e.ctrlKey
            && !e.altKey && !e.metaKey && e.currentTarget.selectionStart === 0 && e.currentTarget.selectionEnd === 0) {
            e.preventDefault();
            if (e.repeat || takingBack.current) return;
            takingBack.current = true;
            void onTakeBack().then(restoreItems).finally(() => { takingBack.current = false; });
        } else if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            if (e.repeat) return;
            if (internalValue.trim() || attachments.length > 0 || chips.length > 0) void handleSendMessage(e.ctrlKey || e.metaKey);
            else shake();
        } else if (e.key === 'Escape' && isLoading && onStop && !showSkillsGallery) {
            // Claude Code's Esc: stops the running turn (menus and dictation took theirs above).
            e.preventDefault();
            // A held key repeats keydown: one press is one Stop.
            if (!e.repeat) onStop();
        }
    };

    // #14 hata: Enter with nothing to send. The class comes off by itself, so the next one shakes again.
    const shake = () => {
        const box = textareaRef.current?.closest('.composer');
        if (!box || calm()) return;
        box.classList.add('is-shaking');
        box.addEventListener('animationend', () => box.classList.remove('is-shaking'), { once: true });
    };

    const handleSendMessage = async (now = false) => {
        if (hasPendingRead || filesOverLimit || videosOverLimit || pendingSends.current.has(draftKey)) return;
        if (internalValue.trim() || attachments.length > 0 || chips.length > 0) {
            const trimmed = internalValue.trim();
            if ((isWindowCommand(trimmed) || (!isLoading && trimmed === '/compact')) && onCommand?.(trimmed)) {
                setInternalValue('');
                setValue('');
                adjustHeight(true);
                return;
            }
            let finalMsg = internalValue;
            const images = attachments.filter(a => a.type === 'image').map(a => a.data);
            const videos = attachments
                .filter(a => a.type === 'video')
                .map((a: any) => a.url ? { kind: 'url', url: a.url, name: a.name }
                                       : (a.path ? { kind: 'path', path: a.path, name: a.name } : null))
                .filter(Boolean)
                .slice(0, MAX_VIDEOS);
            const fileAttachments = attachments.filter(a => a.type === 'file');

            // Sidebar-dragged files stay in message text as `[File Attached: <path>]`.
            const sidebarPaths = fileAttachments
                .filter(a => a.source === 'sidebar' && a.path)
                .map(a => `[File Attached: ${a.path}]`)
                .join('\n');
            if (sidebarPaths) finalMsg += (finalMsg ? '\n\n' : '') + sidebarPaths;

            // User-picked/dropped/pasted files go in the structured `files` field.
            const filesToSend: UserFileAttachment[] = fileAttachments
                .filter(a => a.source !== 'sidebar')
                .map((a): UserFileAttachment | null => {
                    if (a.path) return { name: a.name, path: a.path };
                    if (a.data) return { name: a.name, data: a.data };
                    return null;
                })
                .filter((x): x is UserFileAttachment => x !== null);

            const onPhone = isRemotePage();
            const content = { message: finalMsg.trim(), images, videos, files: filesToSend };
            const minimumBody = onPhone ? serializeChatRequest(content) : '';
            if (isRemotePage() && new Blob([minimumBody]).size > UPLOAD_TOTAL_MAX) {
                setFileError(phoneChatSizeError(new Blob([minimumBody]).size, content));
                return;
            }
            launch(textareaRef.current);
            const files = filesToSend.length ? filesToSend : undefined;
            const sent = isLoading && now ? onSendMessage(finalMsg, images, videos, files, 'now')
                : onSendMessage(finalMsg, images, videos, files);
            if (isLoading) {
                // Let the next message be written even if HTTP is slow. A refusal
                // restores only this draft, in its own chat, before newer typing.
                latestDraft.current = { draftKey, text: '', attachments: [] };
                setInternalValue('');
                setValue('');
                setAttachments([]);
                setFileError(null);
                adjustHeight(true);
                const result = await sent;
                if (result === false || typeof result === 'string') {
                    restore({ text: internalValue, attachments });
                    if (typeof result === 'string' && draftKeyRef.current === draftKey) setFileError(result);
                }
                return;
            }
            if (onPhone && sent) {
                pendingSends.current.add(draftKey);
                let result: Awaited<typeof sent>;
                try {
                    result = await sent;
                } finally {
                    pendingSends.current.delete(draftKey);
                }
                const current = latestDraft.current;
                const stillEditing = hostRef.current && current.draftKey === draftKey;
                if (typeof result === 'string') {
                    if (stillEditing) setFileError(result);
                    return;
                }
                if (result === false) return;
                if (!stillEditing) {
                    const stored = drafts?.get(draftKey);
                    if (stored?.text === internalValue && stored?.attachments === attachments) drafts?.delete(draftKey);
                    return;
                }
                if (current.text !== internalValue || current.attachments !== attachments) return;
            }
            setInternalValue("");
            setValue("");
            setAttachments([]);
            setFileError(null);
            adjustHeight(true);
        }
    };

    const restore = (draft: ComposerDraft) => {
        // These rows have already left the server. Preserve even over-limit
        // attachments and put any typing during the request after them.
        const merge = (current: ComposerDraft): ComposerDraft => ({
            text: [draft.text, current.text].filter(Boolean).join('\n\n'),
            attachments: [...draft.attachments, ...current.attachments],
        });
        if (draftKeyRef.current !== draftKey || !hostRef.current) {
            drafts?.set(draftKey, merge(drafts.get(draftKey) ?? { text: '', attachments: [] }));
            return;
        }
        const next = merge(latestDraft.current);
        latestDraft.current = { ...next, draftKey };
        setInternalValue(next.text);
        setAttachments(next.attachments);
        scheduleDeferred(() => { textareaRef.current?.focus(); adjustHeight(); });
    };
    const restoreItems = (items: Withdrawn[]) => {
        if (!items.length) return;
        restore({
            text: items.map(item => item.message).filter(Boolean).join('\n\n'),
            attachments: items.flatMap(item => [
                ...(item.images ?? []).map((data, i) => ({ name: 'image-' + (i + 1), data, type: 'image' as const })),
                ...(item.videos ?? []).map(v => ({
                    name: v.name || v.url || v.path || 'video', data: '', type: 'video' as const, path: v.path, url: v.url,
                })),
                ...(item.files ?? []).map(f => ({
                    ...f, data: 'data' in f ? f.data : '', type: 'file' as const,
                })),
            ]),
        });
    };
    const hint = t('queue.addHint', { key: typeof navigator !== 'undefined' && /Mac/.test(navigator.platform) ? 'Cmd' : 'Ctrl' });
    const hasDraft = Boolean(internalValue.trim()) || attachments.length > 0 || chips.length > 0;

    return (
        <div ref={hostRef} className={cn("composer-host", className)}>
            <AnimatePresence>
                {showCommandPalette && (
                    <motion.div
                        ref={commandPaletteRef}
                        className="composer-pop"
                        initial={{ opacity: 0, y: 5 }}
                        animate={{ opacity: 1, y: 0 }}
                        exit={{ opacity: 0, y: 5 }}
                    >
                        <div className="composer-pop-list custom-scrollbar">
                            {filteredSuggestions.map((suggestion, index) => (
                                <div
                                    key={suggestion.prefix}
                                    className="composer-pop-row"
                                    data-active={activeSuggestion === index || undefined}
                                    onClick={() => {
                                        setInternalValue(suggestion.prefix + ' ');
                                        setShowCommandPalette(false);
                                    }}
                                >
                                    <span className="composer-pop-ic">{suggestion.icon}</span>
                                    <span className="composer-pop-label">{suggestion.label}</span>
                                    {suggestion.isSkill && <span className="composer-pop-tag">skill</span>}
                                    <span className="composer-pop-key">{suggestion.prefix}</span>
                                </div>
                            ))}
                        </div>
                    </motion.div>
                )}
            </AnimatePresence>

            <AnimatePresence>
                {showMentionMenu && (
                    <motion.div
                        ref={mentionMenuRef}
                        data-testid="mention-menu"
                        className="composer-pop"
                        initial={{ opacity: 0, y: 5 }}
                        animate={{ opacity: 1, y: 0 }}
                        exit={{ opacity: 0, y: 5 }}
                    >
                        <div className="composer-pop-k">{t('mention.menuTitle')}</div>
                        <div role="listbox" aria-label={t('mention.menuTitle')} className="composer-pop-list custom-scrollbar">
                            {mentionOptions.map((target, index) => (
                                <div
                                    key={target.id}
                                    role="option"
                                    aria-selected={activeMention === index}
                                    data-testid={`mention-option-${target.id}`}
                                    data-active={activeMention === index || undefined}
                                    // Keep the textarea focused, or the caret the pick needs is lost.
                                    onMouseDown={(e) => e.preventDefault()}
                                    onMouseEnter={() => setActiveMention(index)}
                                    onClick={() => pickMention(target.id)}
                                    className="composer-pop-row"
                                >
                                    <span className="composer-pop-key is-lead">#{target.id}</span>
                                    <span className="composer-pop-label">{target.title}</span>
                                    {target.parentId != null && (
                                        <>
                                            <span className="composer-pop-tag">{t('mention.branch')}</span>
                                            <span className="composer-pop-key">
                                                {t('mention.branchOf', { no: target.parentId, ad: target.parentTitle ?? '' })}
                                            </span>
                                        </>
                                    )}
                                </div>
                            ))}
                        </div>
                    </motion.div>
                )}
            </AnimatePresence>

            {/* Skills & Komutlar galerisi (açıklamalı, aranabilir katalog) */}
            {showSkillsGallery && (
                <div ref={galleryRef}>
                    <SkillsGallery
                        meta={commandMeta}
                        skills={skills}
                        provider={galleryProvider}
                        onSelect={handleSelectCommand}
                        onClose={() => setShowSkillsGallery(false)}
                    />
                </div>
            )}

            {chips.length > 0 && (
                <div className="composer-chips" data-testid="browser-chips">
                    {chips.map((chip, i) => (
                        <span key={chip.key} className="composer-chip" title={chip.type === 'note' ? chip.note.comment : chip.url}>
                            <span className="composer-chip-n" aria-hidden="true">{chip.type === 'note' ? noteNumber(chip.note, i) : i + 1}</span>
                            <span className="composer-chip-label">{chipLabel(chip)}</span>
                            <button
                                type="button"
                                aria-label={`${t('chat.chipRemove')}: ${chipLabel(chip)}`}
                                onClick={() => dismissBrowserChip(currentChatId, chip)}
                                className="composer-chip-x"
                            >
                                <XIcon size={12} aria-hidden="true" />
                            </button>
                        </span>
                    ))}
                </div>
            )}

            <AnimatePresence>
                {attachments.length > 0 && (
                    <div className="composer-atts no-scrollbar">
                        {attachments.map((file, index) => (
                            <motion.div
                                key={index}
                                initial={{ opacity: 0, scale: 0.8, x: -10 }}
                                animate={{ opacity: 1, scale: 1, x: 0 }}
                                exit={{ opacity: 0, scale: 0.8 }}
                                className="composer-att"
                            >
                                {file.type === 'image' && file.data ? (
                                    <ZoomableImage src={file.data} name={file.name || t('chat.image.attachment', { n: index + 1 })} />
                                ) : file.type === 'video' ? (
                                    <span className="composer-att-file" title={file.name}>
                                        <span aria-hidden="true">🎬</span>
                                        <span>{file.url ? 'URL' : file.name}</span>
                                    </span>
                                ) : (
                                    <span className="composer-att-file">
                                        <FileUp size={16} aria-hidden="true" />
                                        <span>{file.name}</span>
                                    </span>
                                )}
                                <button
                                    type="button"
                                    aria-label={t('approval.close')}
                                    onClick={() => setAttachments(prev => prev.filter((_, i) => i !== index))}
                                    className="composer-att-x"
                                >
                                    <XIcon size={12} aria-hidden="true" />
                                </button>
                            </motion.div>
                        ))}
                    </div>
                )}
            </AnimatePresence>

            {/* The mockup composer: one box, the text area flanked by its tools, send at the end. */}
            <div
                className="composer"
                data-guide="composer-input"
                data-focused={inputFocused || undefined}
                data-disabled={disabled || undefined}
            >
                <input
                    type="file"
                    ref={fileInputRef}
                    onChange={handleFileChange}
                    className="hidden"
                    multiple
                />
                <button
                    type="button"
                    onClick={() => fileInputRef.current?.click()}
                    className="icon-btn"
                    data-guide="composer-attach"
                    aria-label={t('composer.addImage')}
                    title={t('composer.addImage')}
                >
                    <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><path d="M14.5 9.5l-5 5a3 3 0 01-4.2-4.2l5.6-5.6a2 2 0 012.8 2.8l-5.4 5.4a1 1 0 01-1.4-1.4l4.8-4.8" /></svg>
                </button>
                <label className="sr-only" htmlFor={inputId}>{t('chat.placeholder')}</label>
                <textarea
                    id={inputId}
                    ref={textareaRef}
                    rows={1}
                    value={internalValue}
                    onChange={(e) => {
                        setInternalValue(e.target.value);
                        syncCaret(e.target);
                        adjustHeight();
                    }}
                    onSelect={(e) => syncCaret(e.currentTarget)}
                    onKeyDown={handleKeyDown}
                    onPaste={handlePaste}
                    onDrop={handleDrop}
                    onDragOver={(e) => {
                        e.preventDefault();
                        e.dataTransfer.dropEffect = 'copy';
                    }}
                    onFocus={() => setInputFocused(true)}
                    onBlur={() => setInputFocused(false)}
                    // The narrow chat strip (<= 520 px, mockup rule) gets the short placeholder.
                    placeholder={disabled ? disabledPlaceholder : (narrow && shortPlaceholder ? shortPlaceholder : placeholder)}
                    disabled={disabled}
                    // readOnly, not disabled: a disabled textarea loses focus
                    // and cannot hold a selection, and the live transcript is
                    // written by moving the caret inside this element.
                    readOnly={dictating}
                    className="custom-scrollbar"
                />
                <button
                    type="button"
                    data-mic-button
                    onClick={handleMicClick}
                    disabled={micBlocked || voice.state === 'transcribing'}
                    aria-pressed={voice.state === 'recording'}
                    aria-label={voice.state === 'recording' ? t('mic.stop') : t('mic.start')}
                    title={
                        micBlocked ? t('mic.err.server')
                            : voice.state === 'recording' ? t('mic.stop')
                            : voice.state === 'transcribing' ? t('mic.transcribing')
                            : t('mic.start')
                    }
                    className="icon-btn composer-mic"
                    data-guide="composer-mic"
                    data-voice={voice.state}
                >
                    <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><rect x="7.5" y="3" width="5" height="9" rx="2.5" /><path d="M5 10a5 5 0 0010 0M10 15v2.5" /></svg>
                    {voice.state === 'recording' && (
                        <span className="composer-rec num">{formatElapsed(voice.elapsedMs)}</span>
                    )}
                </button>
                {commandMeta.length > 0 && (
                    <button
                        type="button"
                        data-gallery-button
                        aria-pressed={showSkillsGallery}
                        onClick={() => { setShowSkillsGallery(v => !v); setShowCommandPalette(false); }}
                        className="icon-btn"
                        aria-label={t('skills.title')}
                        title={t('skills.title')}
                    >
                        <Sparkles size={17} aria-hidden="true" />
                    </button>
                )}
                {isLoading && (
                    <button
                        type="button"
                        onClick={onStop}
                        className="send is-stop"
                        title={t('composer.stop')}
                        data-stop-button
                        // Keeps the guide's "composer-send" spot while a turn runs with no draft.
                        data-guide={hasDraft ? undefined : 'composer-send'}
                    >
                        <Square size={13} className="fill-current" aria-hidden="true" />
                        <span className="sr-only">{t('composer.stop')}</span>
                    </button>
                )}
                {/* While a turn runs, Send appears only with something to queue. */}
                {(!isLoading || hasDraft) && (
                    <button
                        type="button"
                        onClick={() => void handleSendMessage()}
                        // `sendBlockedByDictation`, not just `dictating`: the box is
                        // still showing unconfirmed interim text while `transcribing`
                        // too, AND for one more render after an error commits state
                        // back to `idle` but before the restore effect has run — Send
                        // used to stay enabled through both windows (audit findings,
                        // 3 Sep 2026).
                        disabled={disabled || sendBlockedByDictation || hasPendingRead || filesOverLimit || videosOverLimit || !hasDraft}
                        data-send-button
                        data-guide="composer-send"
                        title={isLoading ? hint : t('composer.sendTitle')}
                        className="send"
                        data-queue={isLoading || undefined}
                    >
                        <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><path d="M10 15.5V4.5M5.5 9L10 4.5 14.5 9" /></svg>
                        <span className="sr-only">{isLoading ? t('queue.add') : t('composer.send')}</span>
                    </button>
                )}
            </div>

            {isLoading && onTakeBack && <div className="composer-notes composer-keys">{hint}</div>}
            {(resolvedMentions.length > 0 || voice.state === 'transcribing' || voice.error || videoCapNotice || visibleFileError) && (
                <div className="composer-notes">
                    {videoCapNotice && (
                        <span data-video-cap-note className="composer-note is-error">{t('composer.videoLimit')}</span>
                    )}
                    {visibleFileError && (
                        <span data-file-error-note className="composer-note is-error">{t(visibleFileError)}</span>
                    )}
                    {resolvedMentions.length > 0 && (
                        <div
                            data-testid="mention-resolved"
                            aria-label={t('mention.resolved')}
                            title={t('mention.resolved')}
                            className="composer-mentions"
                        >
                            {resolvedMentions.map(m => (
                                <span key={m.id}>
                                    <span className="num">@{m.id}</span> → <b>{m.label}</b>
                                </span>
                            ))}
                        </div>
                    )}
                    {voice.state === 'transcribing' && (
                        // Visible text, not only the button title: on a
                        // CPU-only machine this state lasts several seconds
                        // and is the only sign the recording was kept.
                        <span data-mic-transcribing className="composer-note">{t('mic.transcribing')}</span>
                    )}
                    {voice.error && (
                        // Inline text, NOT a toast: the error has to stay next
                        // to the button so it is still visible while the user
                        // tries again. The raw detail goes in `title` — no
                        // jargon on screen.
                        <span
                            data-mic-error
                            className="composer-note is-error"
                            title={voice.error.detail || t(`mic.err.${voice.error.kind}` as any)}
                        >{t(`mic.err.${voice.error.kind}` as any)}</span>
                    )}
                </div>
            )}
        </div>
    );
}

interface ActionButtonProps {
    icon: React.ReactNode;
    label: string;
}

function ActionButton({ icon, label }: ActionButtonProps) {
    const [isHovered, setIsHovered] = useState(false);
    
    return (
        <motion.button
            type="button"
            whileHover={{ scale: 1.05, y: -2 }}
            whileTap={{ scale: 0.97 }}
            onHoverStart={() => setIsHovered(true)}
            onHoverEnd={() => setIsHovered(false)}
            className="flex items-center gap-2 px-4 py-2 bg-neutral-900 hover:bg-neutral-800 rounded-full border border-neutral-800 text-neutral-400 hover:text-white transition-all relative overflow-hidden group"
        >
            <div className="relative z-10 flex items-center gap-2">
                {icon}
                <span className="text-xs relative z-10">{label}</span>
            </div>
            
            <AnimatePresence>
                {isHovered && (
                    <motion.div 
                        className="absolute inset-0 bg-gradient-to-r from-violet-500/10 to-indigo-500/10"
                        initial={{ opacity: 0 }}
                        animate={{ opacity: 1 }}
                        exit={{ opacity: 0 }}
                        transition={{ duration: 0.2 }}
                    />
                )}
            </AnimatePresence>
            
            <motion.span 
                className="absolute bottom-0 left-0 w-full h-0.5 bg-gradient-to-r from-violet-500 to-indigo-500"
                initial={{ width: 0 }}
                whileHover={{ width: "100%" }}
                transition={{ duration: 0.3 }}
            />
        </motion.button>
    );
}

const rippleKeyframes = `
@keyframes ripple {
  0% { transform: scale(0.5); opacity: 0.6; }
  100% { transform: scale(2); opacity: 0; }
}
`;

if (typeof document !== 'undefined') {
    const style = document.createElement('style');
    style.innerHTML = rippleKeyframes;
    document.head.appendChild(style);
}
