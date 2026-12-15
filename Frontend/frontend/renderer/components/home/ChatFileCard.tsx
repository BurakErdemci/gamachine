import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import axios from "axios";
import {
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
  X,
} from "lucide-react";

import { useLang } from "../../lib/i18n";

/**
 * A file card in a message (the agent's `send_file` tool).
 * Renders for markdown links targeting `gamachine-file:<id>`.
 *
 * Metadata (`name`, `size`, `mime`, `caption`) is fetched lazily from
 * `GET /chat-files/<id>/meta` (small JSON, fits one remote reply frame).
 * File bytes are only fetched on user action ("Aç" / "Kaydet"):
 * - On desktop: `axios.get(/chat-files/<id>, { responseType: "blob" })`
 * - On phone web remote (`remote://backend`): `fetch(/chat-files/<id>/stream)`
 *   so httpShim routes directly over `ui_stream_open` in 64 KiB chunks and
 *   files larger than one reply frame (up to 30 MB) never fail `too_large`.
 *
 * HTML and SVG are NEVER rendered or executed inline.
 */

const REMOTE_BASE = "remote://backend";
const TEXT_PREVIEW_MAX_BYTES = 1024 * 1024;
const META_CACHE_MAX = 128;
const BIDI_CONTROLS = /[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/g;

export interface ChatFileMeta {
  id: string;
  name: string;
  caption: string;
  mime: string;
  size: number;
  kind: string;
}

type MetaResult = { meta: ChatFileMeta } | { reason: "notFound" | "failed" };
type MetaSlot = { refs: number; promise: Promise<MetaResult> };

const metaSlots = new Map<string, MetaSlot>();
const metaReady = new Map<string, ChatFileMeta>();

/** Tests only: start from an empty metadata cache. */
export function resetChatFilesForTests() {
  metaSlots.clear();
  metaReady.clear();
}

function keepMeta(id: string, meta: ChatFileMeta) {
  metaReady.delete(id);
  metaReady.set(id, meta);
  while (metaReady.size > META_CACHE_MAX) {
    const oldId = metaReady.keys().next().value as string;
    metaReady.delete(oldId);
  }
}

const backendBase = (): Promise<string> =>
  Promise.resolve((window as any).ipc?.invoke?.("get-backend-base-url"))
    .then((base) => (typeof base === "string" ? base.replace(/\/$/, "") : ""))
    .catch(() => "");

async function loadMeta(id: string): Promise<MetaResult> {
  try {
    const base = await backendBase();
    const res = await axios.get(`${base}/chat-files/${id}/meta`);
    const data = res?.data;
    if (!data || typeof data.name !== "string") return { reason: "failed" };
    return {
      meta: {
        id: String(data.id ?? id),
        name: data.name || "file",
        caption: typeof data.caption === "string" ? data.caption : "",
        mime: typeof data.mime === "string" ? data.mime : "application/octet-stream",
        size: typeof data.size === "number" && Number.isFinite(data.size) ? data.size : 0,
        kind: typeof data.kind === "string" ? data.kind : "file",
      },
    };
  } catch (err: any) {
    const status = err?.response?.status;
    return { reason: status === 404 || status === 403 ? "notFound" : "failed" };
  }
}

function acquireMeta(id: string): MetaSlot {
  let slot = metaSlots.get(id);
  if (!slot) {
    const cached = metaReady.get(id);
    const created: MetaSlot = { refs: 0, promise: Promise.resolve({ reason: "failed" }) };
    created.promise = cached
      ? Promise.resolve({ meta: cached })
      : loadMeta(id).then((result) => {
          if ("meta" in result) keepMeta(id, result.meta);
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

async function fetchFileBlob(id: string, fallbackMime: string): Promise<Blob> {
  const base = await backendBase();
  if (base.startsWith(REMOTE_BASE)) {
    const res = await fetch(`${base}/chat-files/${id}/stream`);
    if (!res.ok) {
      const err: any = new Error(`HTTP ${res.status}`);
      err.status = res.status;
      throw err;
    }
    const blob = await res.blob();
    return blob.type ? blob : new Blob([blob], { type: fallbackMime || "application/octet-stream" });
  }
  const res = await axios.get(`${base}/chat-files/${id}`, { responseType: "blob" });
  const blob = res.data as Blob;
  return blob.type ? blob : new Blob([blob], { type: fallbackMime || "application/octet-stream" });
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

type FileCategory = "code" | "audio" | "video" | "archive" | "text" | "image" | "generic";

export function fileCategory(mime: string, name: string): FileCategory {
  const m = mime.toLowerCase().split(";")[0].trim();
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
  if (m === "application/pdf" || m.startsWith("text/") || ["pdf", "txt", "md", "csv", "log", "doc", "docx"].includes(ext)) {
    return "text";
  }
  return "generic";
}

function FileTypeIcon({ category }: { category: FileCategory }) {
  const props = { size: 18, "aria-hidden": true as const };
  switch (category) {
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
  const closeRef = useRef<HTMLButtonElement>(null);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  const handleCopy = () => {
    navigator.clipboard?.writeText?.(text);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  };

  return createPortal(
    <div
      role="dialog"
      aria-modal="true"
      aria-label={name}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 9000,
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        padding: "24px",
        background: "color-mix(in srgb, var(--shell-bg, #111) 82%, transparent)",
      }}
    >
      <div
        style={{
          display: "flex",
          flexDirection: "column",
          width: "min(760px, 94vw)",
          maxHeight: "82vh",
          borderRadius: "var(--radius-lg, 10px)",
          background: "var(--paper, #1e1e1e)",
          color: "var(--ink, #eee)",
          boxShadow: "0 18px 48px rgba(0,0,0,0.35), inset 0 0 0 1px var(--paper-line-strong, rgba(255,255,255,0.12))",
          overflow: "hidden",
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: "8px",
            padding: "10px 14px",
            borderBottom: "1px solid var(--paper-line, rgba(255,255,255,0.08))",
            background: "var(--paper-sunk, rgba(0,0,0,0.12))",
          }}
        >
          <span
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
          </span>
          <div style={{ display: "flex", alignItems: "center", gap: "6px", flexShrink: 0 }}>
            <button
              type="button"
              onClick={handleCopy}
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: "5px",
                padding: "4px 9px",
                borderRadius: "var(--radius-sm, 6px)",
                border: "1px solid var(--paper-line-strong, rgba(255,255,255,0.14))",
                background: "transparent",
                color: "var(--ink, inherit)",
                fontSize: "var(--fs-small, 12px)",
                cursor: "pointer",
              }}
            >
              {copied ? <Check size={13} aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}
              {copied ? t("chat.file.copied") : t("chat.file.copy")}
            </button>
            <button
              type="button"
              onClick={onSave}
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: "5px",
                padding: "4px 9px",
                borderRadius: "var(--radius-sm, 6px)",
                border: "1px solid var(--paper-line-strong, rgba(255,255,255,0.14))",
                background: "transparent",
                color: "var(--ink, inherit)",
                fontSize: "var(--fs-small, 12px)",
                cursor: "pointer",
              }}
            >
              <Download size={13} aria-hidden="true" />
              {t("chat.file.save")}
            </button>
            <button
              ref={closeRef}
              type="button"
              aria-label={t("chat.file.close")}
              onClick={onClose}
              style={{
                display: "inline-flex",
                alignItems: "center",
                justifyContent: "center",
                width: "28px",
                height: "28px",
                borderRadius: "var(--radius-sm, 6px)",
                border: 0,
                background: "transparent",
                color: "var(--ink-dim, inherit)",
                cursor: "pointer",
              }}
            >
              <X size={16} aria-hidden="true" />
            </button>
          </div>
        </div>
        <pre
          className="custom-scrollbar"
          style={{
            margin: 0,
            padding: "14px 16px",
            overflow: "auto",
            fontFamily: "var(--font-mono, monospace)",
            fontSize: "12.5px",
            lineHeight: 1.55,
            whiteSpace: "pre-wrap",
            wordBreak: "break-word",
          }}
        >
          {text}
        </pre>
      </div>
    </div>,
    document.body,
  );
};

export const ChatFileCard = ({ id, label }: { id: string; label?: string }) => {
  const { t } = useLang();
  const fallback = parseLabelFallback(label, id);
  const [metaState, setMetaState] = useState<MetaResult | null>(() => {
    const cached = metaReady.get(id);
    return cached ? { meta: cached } : null;
  });
  const [busy, setBusy] = useState<"open" | "save" | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [previewText, setPreviewText] = useState<string | null>(null);
  const [audioUrl, setAudioUrl] = useState<string | null>(null);
  const openBtnRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    let live = true;
    const cached = metaReady.get(id);
    setMetaState(cached ? { meta: cached } : null);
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

  const meta = metaState && "meta" in metaState ? metaState.meta : null;
  const notFound = metaState && "reason" in metaState && metaState.reason === "notFound";
  const name = (meta?.name || fallback.name).replace(BIDI_CONTROLS, "") || "file";
  const caption = meta?.caption || fallback.caption;
  const mime = meta?.mime || "application/octet-stream";
  const sizeLabel = meta ? formatFileSize(meta.size) : "";
  const ext = fileExtension(name).toUpperCase();
  const category = fileCategory(mime, name);

  const handleSave = async () => {
    if (busy) return;
    setBusy("save");
    setActionError(null);
    try {
      const blob = await fetchFileBlob(id, mime);
      triggerBlobDownload(blob, name);
    } catch (err: any) {
      const status = err?.status ?? err?.response?.status;
      setActionError(t(status === 404 || status === 403 ? "chat.file.notFound" : "chat.file.failed"));
    } finally {
      setBusy(null);
    }
  };

  const handleOpen = async () => {
    if (busy) return;
    if (audioUrl) {
      URL.revokeObjectURL(audioUrl);
      setAudioUrl(null);
      return;
    }
    setBusy("open");
    setActionError(null);
    try {
      const blob = await fetchFileBlob(id, mime);
      if (isSafeAudio(mime, name) && isSafeAudio(blob.type, name)) {
        setAudioUrl(URL.createObjectURL(blob));
      } else if (isSafeTextPreview(mime, name, meta?.size ?? blob.size)) {
        setPreviewText(await blob.text());
      } else {
        // HTML, SVG, archives, PDFs and binaries never execute inline: trigger attachment download.
        triggerBlobDownload(blob, name);
      }
    } catch (err: any) {
      const status = err?.status ?? err?.response?.status;
      setActionError(t(status === 404 || status === 403 ? "chat.file.notFound" : "chat.file.failed"));
    } finally {
      setBusy(null);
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
      <div style={{ display: "flex", alignItems: "center", gap: "10px", minWidth: 0 }}>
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
            background: "var(--paper, rgba(255,255,255,0.06))",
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
          <button
            ref={openBtnRef}
            type="button"
            disabled={busy !== null}
            onClick={handleOpen}
            aria-label={`${t("chat.file.open")}: ${name}`}
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: "5px",
              height: "28px",
              padding: "0 9px",
              borderRadius: "var(--radius-sm, 6px)",
              border: "1px solid var(--paper-line-strong, rgba(128,128,128,0.28))",
              background: "var(--paper, transparent)",
              color: "var(--ink, inherit)",
              fontSize: "var(--fs-small, 12px)",
              fontWeight: 500,
              cursor: busy ? "wait" : "pointer",
            }}
          >
            {busy === "open" ? <Loader2 size={13} className="animate-spin" aria-hidden="true" /> : <ExternalLink size={13} aria-hidden="true" />}
            {busy === "open" ? t("chat.file.downloading") : t("chat.file.open")}
          </button>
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
              background: "var(--paper, transparent)",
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

      {audioUrl && (
        <audio
          controls
          src={audioUrl}
          style={{ width: "100%", height: "34px" }}
        />
      )}

      {actionError && (
        <div role="alert" style={{ fontSize: "var(--fs-meta, 11.5px)", color: "var(--ink-dim, inherit)" }}>
          {actionError}
        </div>
      )}

      {previewText !== null && (
        <TextPreviewModal
          name={name}
          text={previewText}
          onSave={handleSave}
          onClose={() => {
            setPreviewText(null);
            openBtnRef.current?.focus();
          }}
        />
      )}
    </div>
  );
};
