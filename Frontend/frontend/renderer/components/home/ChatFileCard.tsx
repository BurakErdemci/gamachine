import { useCallback, useEffect, useRef, useState } from "react";
import dynamic from "next/dynamic";
import axios from "axios";
import {
  Box,
  Check,
  Copy,
  Download,
  ExternalLink,
  File,
  FileArchive,
  FileAudio,
  FileCode2,
  FileImage,
  FileText,
  FileVideo,
  Loader2,
  Play,
} from "lucide-react";

import { useLang } from "../../lib/i18n";
import {
  backendBase, fileFailure, getMediaBlob, hasChatMedia, hasStartedChatMedia,
  isStreamLimit, REMOTE_BASE, retryMedia, useChatMedia,
} from "../../lib/chatMedia";
import { queueRemoteFile, remoteFileClickOrder, type RemoteFileRequest } from "../../lib/remoteFileQueue";
import { routeForFile } from "../model-viewer/extensions";
import { ChatFileDialog } from "./ChatFileDialog";
import { ChatPdfPreview } from "./ChatPdfPreview";
import { ZoomableImage } from "./ZoomableImage";

const ModelPreviewPanel = dynamic(() => import("../model-viewer/ModelPreviewPanel"), { ssr: false });

/**
 * A file card in a message (the agent's `send_file` tool).
 * Renders for markdown links targeting `gamachine-file:<id>`.
 *
 * Metadata (`name`, `size`, `mime`, `caption`) is fetched lazily from
 * `GET /chat-files/<id>/meta` (small JSON, fits one remote reply frame).
 * Image and video bytes load when visible unless a remote file needs explicit approval:
 * - On desktop: `axios.get(/chat-files/<id>, { responseType: "blob" })`
 * - On phone web remote (`remote://backend`): `fetch(/chat-files/<id>/stream)`
 *   so httpShim routes directly over `ui_stream_open` in 64 KiB chunks and
 *   files larger than one reply frame (up to 30 MB) never fail `too_large`.
 *
 * HTML and SVG are NEVER rendered or executed inline.
 */

const REMOTE_AUTO_LOAD_MAX = 8 * 1024 * 1024;
const INLINE_IMAGE_TYPES = new Set(["image/png", "image/jpeg", "image/gif", "image/webp"]);
const TEXT_PREVIEW_MAX_BYTES = 1024 * 1024;
const META_CACHE_MAX = 128;
const BIDI_CONTROLS = /[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/g;

export interface ChatFileMeta {
  id: string;
  name: string;
  caption: string;
  mime: string;
  size: number | null;
  kind: string;
  inline_ok: boolean;
}

type ReadyMeta = { meta: ChatFileMeta; remote: boolean };
type MetaResult = ReadyMeta | { reason: "notFound" | "failed" };
type MetaSlot = { refs: number; promise: Promise<MetaResult> };

const metaSlots = new Map<string, MetaSlot>();
const metaReady = new Map<string, ReadyMeta>();

/** Tests only: start from an empty metadata cache. */
export function resetChatFilesForTests() {
  metaSlots.clear();
  metaReady.clear();
}

function keepMeta(id: string, result: ReadyMeta) {
  metaReady.delete(id);
  metaReady.set(id, result);
  while (metaReady.size > META_CACHE_MAX) {
    const oldId = metaReady.keys().next().value as string;
    metaReady.delete(oldId);
  }
}

async function loadMeta(id: string): Promise<MetaResult> {
  try {
    const base = await backendBase();
    const res = await axios.get(`${base}/chat-files/${id}/meta`);
    const data = res?.data;
    if (!data || typeof data.name !== "string") return { reason: "failed" };
    return {
      remote: base.startsWith(REMOTE_BASE),
      meta: {
        id: String(data.id ?? id),
        name: data.name || "file",
        caption: typeof data.caption === "string" ? data.caption : "",
        mime: typeof data.mime === "string" ? data.mime : "application/octet-stream",
        size: typeof data.size === "number" && Number.isFinite(data.size) && data.size >= 0 ? data.size : null,
        kind: typeof data.kind === "string" ? data.kind : "file",
        inline_ok: data.inline_ok === true,
      },
    };
  } catch (error) {
    return { reason: fileFailure(error) };
  }
}

function acquireMeta(id: string): MetaSlot {
  let slot = metaSlots.get(id);
  if (!slot) {
    const cached = metaReady.get(id);
    const created: MetaSlot = { refs: 0, promise: Promise.resolve({ reason: "failed" }) };
    created.promise = cached
      ? Promise.resolve(cached)
      : loadMeta(id).then((result) => {
          if ("meta" in result) keepMeta(id, result);
          return result;
        });
    metaSlots.set(id, created);
    slot = created;
  }
  slot.refs += 1;
  return slot;
}

function releaseMeta(id: string, slot: MetaSlot) {
  slot.refs -= 1;
  if (slot.refs > 0) return;
  if (metaSlots.get(id) === slot) metaSlots.delete(id);
}

function fetchRemoteFile(id: string, request: RemoteFileRequest): Promise<Blob> {
  return retryMedia(() => queueRemoteFile(async (signal, receivedBytes) => {
    const res = await fetch(`${REMOTE_BASE}/chat-files/${id}/stream`, { signal });
    signal.throwIfAborted();
    if (!res.ok) {
      await res.body?.cancel();
      throw Object.assign(new Error(`HTTP ${res.status}`), { status: res.status });
    }
    if (!res.body) return res.blob();
    const body = res.body.pipeThrough(new TransformStream<Uint8Array, Uint8Array>({
      transform(chunk, controller) {
        if (chunk.byteLength > 0) receivedBytes();
        controller.enqueue(chunk);
      },
    }));
    return new Response(body, { headers: res.headers }).blob();
  }, request), isStreamLimit, request.signal);
}

async function fetchFileBlob(id: string, request: RemoteFileRequest): Promise<Blob> {
  const base = await backendBase();
  request.signal.throwIfAborted();
  if (base.startsWith(REMOTE_BASE)) return fetchRemoteFile(id, request);
  const res = await axios.get(`${base}/chat-files/${id}`, { responseType: "blob" });
  return res.data as Blob;
}

function clickedRequest(signal: AbortSignal): RemoteFileRequest {
  const order = remoteFileClickOrder();
  return { signal, priority: () => order, canStart: () => true, onStart: () => {} };
}

export function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  const kb = bytes / 1024;
  if (kb < 1024) return `${kb < 10 ? kb.toFixed(1) : Math.round(kb)} KB`;
  const mb = kb / 1024;
  return `${mb < 10 ? mb.toFixed(1) : Math.round(mb)} MB`;
}

function fileExtension(name: string): string {
  const base = name.split(/[\\/]/).pop() ?? name;
  const dot = base.lastIndexOf(".");
  if (dot <= 0 || dot === base.length - 1) return "";
  return base.slice(dot + 1).toLowerCase();
}

function parseLabelFallback(label: string | undefined, id: string): { name: string; caption: string } {
  const stripped = (label ?? "").replace(/^\s*📎\s*/, "").trim();
  if (!stripped) return { name: id.slice(0, 8), caption: "" };
  const sep = stripped.indexOf(" — ");
  if (sep > 0) {
    return { name: stripped.slice(0, sep).trim(), caption: stripped.slice(sep + 3).trim() };
  }
  return { name: stripped, caption: "" };
}

function isHtmlOrActive(mime: string, name: string): boolean {
  const m = mime.toLowerCase().split(";")[0].trim();
  const ext = fileExtension(name);
  return (
    m === "text/html" ||
    m === "application/xhtml+xml" ||
    m === "image/svg+xml" ||
    ext === "html" ||
    ext === "htm" ||
    ext === "xhtml" ||
    ext === "svg"
  );
}

function isSafeTextPreview(mime: string, name: string, size: number): boolean {
  if (size > TEXT_PREVIEW_MAX_BYTES || isHtmlOrActive(mime, name)) return false;
  const m = mime.toLowerCase().split(";")[0].trim();
  const ext = fileExtension(name);
  if (m.startsWith("text/")) return true;
  if (m === "application/json" || m === "application/xml" || m === "application/toml") return true;
  return ["txt", "md", "markdown", "log", "json", "csv", "tsv", "yaml", "yml", "xml", "cs", "py", "ts", "tsx", "js", "css", "shader"].includes(ext);
}

const audioTypes = new Map([
  ["mp3", "audio/mpeg"], ["wav", "audio/wav"], ["ogg", "audio/ogg"],
  ["flac", "audio/flac"], ["m4a", "audio/mp4"], ["weba", "audio/webm"],
]);

function isSafeAudio(mime: string, name: string): boolean {
  const m = mime.toLowerCase().split(";")[0].trim();
  return audioTypes.get(fileExtension(name)) === m;
}

type FileCategory = "code" | "audio" | "video" | "archive" | "text" | "image" | "model" | "blocked-model" | "generic";

export function fileCategory(mime: string, name: string): FileCategory {
  const m = mime.toLowerCase().split(";")[0].trim();
  if (m === "application/pdf") return "text";
  const route = routeForFile(name);
  if (route === "model" || route === "blocked-model") return route;
  const ext = fileExtension(name);
  if (isSafeAudio(m, name)) return "audio";
  if (m.startsWith("video/") || ["mp4", "webm", "mov", "mkv"].includes(ext)) return "video";
  if (m.startsWith("image/") || ["png", "jpg", "jpeg", "gif", "webp", "svg"].includes(ext)) return "image";
  if (
    m === "application/zip" ||
    m === "application/gzip" ||
    m === "application/x-7z-compressed" ||
    m === "application/x-tar" ||
    m === "application/vnd.rar" ||
    ["zip", "gz", "tgz", "tar", "7z", "rar", "unitypackage"].includes(ext)
  ) {
    return "archive";
  }
  if (
    m === "text/html" ||
    m === "text/css" ||
    m === "text/javascript" ||
    m === "text/typescript" ||
    m === "application/json" ||
    m === "application/xml" ||
    m === "text/x-python" ||
    ["html", "htm", "css", "js", "mjs", "ts", "tsx", "json", "xml", "yaml", "yml", "cs", "py", "shader", "hlsl", "glsl"].includes(ext)
  ) {
    return "code";
  }
  if (m.startsWith("text/") || ["pdf", "txt", "md", "csv", "log", "doc", "docx"].includes(ext)) {
    return "text";
  }
  return "generic";
}

function inlineMediaKind(category: FileCategory, mime: string, name: string, inlineOk: boolean) {
  if (isHtmlOrActive(mime, name)) return null;
  const type = mime.toLowerCase().split(";")[0].trim();
  if (category === "video" && type.startsWith("video/")) return "video";
  if (category === "image" && inlineOk && INLINE_IMAGE_TYPES.has(type)) return "image";
  return null;
}

function FileTypeIcon({ category }: { category: FileCategory }) {
  const props = { size: 18, "aria-hidden": true as const };
  switch (category) {
    case "model":
    case "blocked-model":
      return <Box {...props} />;
    case "code":
      return <FileCode2 {...props} />;
    case "audio":
      return <FileAudio {...props} />;
    case "video":
      return <FileVideo {...props} />;
    case "archive":
      return <FileArchive {...props} />;
    case "text":
      return <FileText {...props} />;
    case "image":
      return <FileImage {...props} />;
    default:
      return <File {...props} />;
  }
}

function triggerBlobDownload(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename || "file";
  a.style.display = "none";
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

const TextPreviewModal = ({
  name,
  text,
  onSave,
  onClose,
}: {
  name: string;
  text: string;
  onSave: () => void;
  onClose: () => void;
}) => {
  const { t } = useLang();
  const [copied, setCopied] = useState(false);

  const handleCopy = () => {
    navigator.clipboard?.writeText?.(text);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  };

  return (
    <ChatFileDialog
      name={name}
      onSave={onSave}
      onClose={onClose}
      actions={
        <button type="button" onClick={handleCopy}>
          {copied ? <Check size={13} aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}
          {copied ? t("chat.file.copied") : t("chat.file.copy")}
        </button>
      }
    >
      <pre className="chat-file-dialog-text custom-scrollbar">{text}</pre>
    </ChatFileDialog>
  );
};

type ChatFileCardProps = { id: string; label?: string };

export const ChatFileCard = (props: ChatFileCardProps) => <FileCard key={props.id} {...props} />;

const FileCard = ({ id, label }: ChatFileCardProps) => {
  const { t } = useLang();
  const fallback = parseLabelFallback(label, id);
  const [metaState, setMetaState] = useState<MetaResult | null>(() => metaReady.get(id) ?? null);
  const [busy, setBusy] = useState<"open" | "save" | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [previewText, setPreviewText] = useState<string | null>(null);
  const [previewModel, setPreviewModel] = useState(false);
  const [audioUrl, setAudioUrl] = useState<string | null>(null);
  const [mediaAttempt, setMediaAttempt] = useState(0);
  const [visible, setVisible] = useState(false);
  const autoVisible = useRef(false);
  const canAutoStart = useCallback(() => autoVisible.current, []);
  const actions = useRef<AbortController | null>(null);
  const [decodeFailed, setDecodeFailed] = useState(false);
  const mediaFrame = useRef<HTMLDivElement>(null);
  const openBtnRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    let live = true;
    const slot = acquireMeta(id);
    slot.promise.then((res) => {
      if (live) setMetaState(res);
    });
    return () => {
      live = false;
      releaseMeta(id, slot);
    };
  }, [id]);

  useEffect(() => {
    return () => {
      if (audioUrl) URL.revokeObjectURL(audioUrl);
    };
  }, [audioUrl]);

  useEffect(() => {
    const controller = new AbortController();
    actions.current = controller;
    return () => controller.abort();
  }, []);

  const readyMeta = metaState && "meta" in metaState ? metaState : null;
  const meta = readyMeta?.meta;
  const notFound = metaState && "reason" in metaState && metaState.reason === "notFound";
  const name = (meta?.name || fallback.name).replace(BIDI_CONTROLS, "") || "file";
  const caption = meta?.caption || fallback.caption;
  const mime = meta?.mime || "application/octet-stream";
  const sizeLabel = meta?.size != null ? formatFileSize(meta.size) : "";
  const ext = fileExtension(name).toUpperCase();
  const category = fileCategory(mime, name);
  const isModel = category === "model";
  const openLabel = t(isModel ? "chat.file.preview" : "chat.file.open");
  const OpenIcon = isModel ? Box : ExternalLink;
  const inlineOk = meta?.inline_ok === true;
  const inlineKind = inlineMediaKind(category, mime, name, inlineOk);
  const isPdf = mime.toLowerCase().split(";")[0].trim() === "application/pdf";
  const saveOnly = isPdf || (!metaState && ext === "PDF") || (category === "image" && !inlineKind);
  const remote = readyMeta?.remote === true;
  const needsClick = remote && (meta?.size == null || meta.size > REMOTE_AUTO_LOAD_MAX);
  const mediaRequested = mediaAttempt > 0 || hasChatMedia(id);
  const loadFile = remote ? fetchRemoteFile : fetchFileBlob;
  const activeMediaId = inlineKind && (mediaRequested || (!needsClick && visible)) ? id : null;
  const media = useChatMedia(activeMediaId, loadFile, mediaAttempt, activeMediaId, {
    remoteStream: remote,
    canStart: remote && !mediaRequested ? canAutoStart : undefined,
  });
  const mediaError = media && "reason" in media ? media.reason : null;
  const mediaBlob = media && "blob" in media ? media : null;
  const mediaPlayable = mediaBlob && inlineMediaKind(category, mediaBlob.blob.type, name, inlineOk) === inlineKind;
  const invalidMedia = decodeFailed || (mediaBlob && !mediaPlayable);
  const video = inlineKind === "video";

  useEffect(() => {
    const frame = mediaFrame.current;
    if (!inlineKind || needsClick || mediaRequested || mediaError || !frame) return;
    if (typeof IntersectionObserver !== "function") {
      autoVisible.current = true;
      setVisible(true);
      return;
    }
    const observer = new IntersectionObserver((entries) => {
      const last = entries[entries.length - 1];
      if (last?.isIntersecting) {
        autoVisible.current = true;
        setVisible(true);
        if (!remote) observer.disconnect();
      } else if (remote && !hasStartedChatMedia(id)) {
        autoVisible.current = false;
        setVisible(false);
      }
    });
    observer.observe(frame);
    return () => observer.disconnect();
  }, [id, inlineKind, needsClick, mediaRequested, mediaError, remote]);

  const closeText = useCallback(() => {
    setPreviewText(null);
    openBtnRef.current?.focus();
  }, []);
  const closeModel = useCallback(() => {
    setPreviewModel(false);
    openBtnRef.current?.focus();
  }, []);
  const readModelBytes = async () => (await getMediaBlob(id, loadFile, remote, actions.current?.signal)).arrayBuffer();

  const handleSave = async () => {
    const signal = actions.current?.signal;
    if (busy || !signal || signal.aborted) return;
    setBusy("save");
    setActionError(null);
    try {
      const blob = await (inlineKind || isModel
        ? getMediaBlob(id, loadFile, remote, signal)
        : loadFile(id, clickedRequest(signal)));
      if (!signal.aborted) triggerBlobDownload(blob, name);
    } catch (error) {
      if (!signal.aborted) setActionError(t(fileFailure(error) === "notFound" ? "chat.file.notFound" : "chat.file.failed"));
    } finally {
      if (!signal.aborted) setBusy(null);
    }
  };

  const handleOpen = async () => {
    if (isModel) {
      setActionError(null);
      setPreviewModel(true);
      return;
    }
    const signal = actions.current?.signal;
    if (busy || !signal || signal.aborted) return;
    if (inlineKind) {
      setActionError(null);
      setMediaAttempt(remoteFileClickOrder());
      return;
    }
    if (audioUrl) {
      setAudioUrl(null);
      return;
    }
    setBusy("open");
    setActionError(null);
    try {
      const blob = await loadFile(id, clickedRequest(signal));
      if (signal.aborted) return;
      if (isSafeAudio(mime, name) && isSafeAudio(blob.type, name)) {
        setAudioUrl(URL.createObjectURL(blob));
      } else if (category !== "archive" && fileExtension(name) !== "pdf" &&
        isSafeTextPreview(mime, name, meta?.size ?? blob.size)) {
        const text = await blob.text();
        if (!signal.aborted) setPreviewText(text);
      } else {
        // HTML, SVG, archives, PDFs and binaries never execute inline: trigger attachment download.
        triggerBlobDownload(blob, name);
      }
    } catch (error) {
      if (!signal.aborted) setActionError(t(fileFailure(error) === "notFound" ? "chat.file.notFound" : "chat.file.failed"));
    } finally {
      if (!signal.aborted) setBusy(null);
    }
  };

  if (notFound) {
    return (
      <div
        className="chat-file-card is-missing"
        data-chat-file-card={id}
        style={{
          display: "inline-flex",
          alignItems: "center",
          gap: "8px",
          margin: "6px 0",
          padding: "7px 11px",
          borderRadius: "var(--radius-md, 8px)",
          background: "var(--paper-sunk, rgba(128,128,128,0.08))",
          boxShadow: "inset 0 0 0 var(--line-w, 1px) var(--paper-line, rgba(128,128,128,0.2))",
          color: "var(--ink-dim, inherit)",
          fontSize: "var(--fs-small, 13px)",
        }}
      >
        <FileTypeIcon category={category} />
        <span style={{ fontFamily: "var(--font-mono, monospace)" }}>{name}</span>
        <span>·</span>
        <span>{t("chat.file.notFound")}</span>
      </div>
    );
  }

  return (
    <div
      className="chat-file-card"
      data-chat-file-card={id}
      data-file-category={category}
      style={{
        display: "flex",
        flexDirection: "column",
        gap: "8px",
        margin: "8px 0",
        padding: "10px 12px",
        maxWidth: "460px",
        borderRadius: "var(--radius-lg, 10px)",
        background: "var(--paper-sunk, rgba(128,128,128,0.08))",
        boxShadow: "inset 0 0 0 var(--line-w, 1px) var(--paper-line-strong, rgba(128,128,128,0.22))",
        color: "var(--ink, inherit)",
      }}
    >
      <div className="chat-file-head">
        <div
          aria-hidden="true"
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            width: "36px",
            height: "36px",
            flexShrink: 0,
            borderRadius: "var(--radius-md, 8px)",
            background: "var(--paper-bg)",
            boxShadow: "inset 0 0 0 var(--line-w, 1px) var(--paper-line, rgba(128,128,128,0.18))",
            color: "var(--ink-dim, inherit)",
          }}
        >
          <FileTypeIcon category={category} />
        </div>

        <div style={{ flex: 1, minWidth: 0 }}>
          <div
            title={name}
            style={{
              fontFamily: "var(--font-mono, monospace)",
              fontSize: "var(--fs-small, 13px)",
              fontWeight: 600,
              overflow: "hidden",
              textOverflow: "ellipsis",
              whiteSpace: "nowrap",
            }}
          >
            {name}
          </div>
          <div
            style={{
              display: "flex",
              alignItems: "center",
              flexWrap: "wrap",
              gap: "6px",
              marginTop: "2px",
              fontSize: "var(--fs-meta, 11.5px)",
              color: "var(--ink-dim, rgba(128,128,128,0.9))",
            }}
          >
            {ext && (
              <span
                style={{
                  fontFamily: "var(--font-mono, monospace)",
                  fontSize: "10.5px",
                  fontWeight: 600,
                  padding: "0 5px",
                  borderRadius: "var(--radius-sm, 4px)",
                  background: "var(--paper-line, rgba(128,128,128,0.16))",
                }}
              >
                {ext}
              </span>
            )}
            {sizeLabel && <span>{sizeLabel}</span>}
            {!metaState && <span role="status">{t("chat.file.loading")}</span>}
            {caption && (
              <span
                title={caption}
                style={{
                  overflow: "hidden",
                  textOverflow: "ellipsis",
                  whiteSpace: "nowrap",
                  maxWidth: "240px",
                }}
              >
                {sizeLabel || ext ? `· ${caption}` : caption}
              </span>
            )}
          </div>
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: "6px", flexShrink: 0 }}>
          {!saveOnly && category !== "blocked-model" && (!inlineKind || mediaError) && <button
            ref={openBtnRef}
            type="button"
            disabled={!isModel && busy !== null}
            onClick={handleOpen}
            aria-haspopup={isModel ? "dialog" : undefined}
            aria-label={`${openLabel}: ${name}`}
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: "5px",
              height: "28px",
              padding: "0 9px",
              borderRadius: "var(--radius-sm, 6px)",
              border: "1px solid var(--paper-line-strong, rgba(128,128,128,0.28))",
              background: "var(--paper-bg)",
              color: "var(--ink, inherit)",
              fontSize: "var(--fs-small, 12px)",
              fontWeight: 500,
              cursor: busy ? "wait" : "pointer",
            }}
          >
            {busy === "open" ? <Loader2 size={13} className="animate-spin" aria-hidden="true" /> : <OpenIcon size={13} aria-hidden="true" />}
            {busy === "open" ? t("chat.file.downloading") : openLabel}
          </button>}
          <button
            type="button"
            disabled={busy !== null}
            onClick={handleSave}
            aria-label={`${t("chat.file.save")}: ${name}`}
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: "5px",
              height: "28px",
              padding: "0 9px",
              borderRadius: "var(--radius-sm, 6px)",
              border: "1px solid var(--paper-line-strong, rgba(128,128,128,0.28))",
              background: "var(--paper-bg)",
              color: "var(--ink, inherit)",
              fontSize: "var(--fs-small, 12px)",
              fontWeight: 500,
              cursor: busy ? "wait" : "pointer",
            }}
          >
            {busy === "save" ? <Loader2 size={13} className="animate-spin" aria-hidden="true" /> : <Download size={13} aria-hidden="true" />}
            {busy === "save" ? t("chat.file.downloading") : t("chat.file.save")}
          </button>
        </div>
      </div>

      {isPdf && readyMeta && (
        <ChatPdfPreview id={id} name={name} remote={readyMeta.remote} onSave={handleSave}
          saveDisabled={busy !== null} saveError={actionError} />
      )}

      {inlineKind && !mediaError && !invalidMedia && (
        <div ref={mediaFrame} className="chat-file-media">
          {mediaBlob ? (
            video ? (
              <video controls playsInline preload="metadata" src={mediaBlob.url} aria-label={name}
                onError={() => setDecodeFailed(true)} />
            ) : (
              <ZoomableImage src={mediaBlob.url} name={name} alt={name} />
            )
          ) : needsClick && !mediaRequested ? (
            <button type="button" className="chat-file-media-load" onClick={handleOpen}>
              {video ? <Play size={22} aria-hidden="true" /> : <FileImage size={22} aria-hidden="true" />}
              <span>{t(video ? "chat.file.loadVideo" : "chat.file.loadImage")}</span>
              {sizeLabel && <small>{sizeLabel}</small>}
            </button>
          ) : (
            <span role="status" aria-label={t("chat.file.mediaLoading")} />
          )}
        </div>
      )}

      {(mediaError || invalidMedia) && (
        <div className="chat-file-media-error" role="alert">
          {t(invalidMedia && video ? "chat.file.videoUnsupported" :
            mediaError === "notFound" ? "chat.file.notFound" : "chat.file.failed")}
        </div>
      )}

      {audioUrl && (
        <audio
          controls
          src={audioUrl}
          style={{ width: "100%", height: "34px" }}
        />
      )}

      {actionError && !previewModel && (
        <div role="alert" style={{ fontSize: "var(--fs-meta, 11.5px)", color: "var(--ink-dim, inherit)" }}>
          {actionError}
        </div>
      )}

      {previewText !== null && (
        <TextPreviewModal
          name={name}
          text={previewText}
          onSave={handleSave}
          onClose={closeText}
        />
      )}

      {previewModel && isModel && (
        <ChatFileDialog name={name} model onSave={handleSave} onClose={closeModel} saveDisabled={busy !== null}>
          <div className="chat-file-dialog-model">
            {actionError && <div role="alert" className="chat-file-media-error">{actionError}</div>}
            <ModelPreviewPanel file={{ path: id, name }} workspacePath={null} readBytes={readModelBytes} />
          </div>
        </ChatFileDialog>
      )}
    </div>
  );
};
