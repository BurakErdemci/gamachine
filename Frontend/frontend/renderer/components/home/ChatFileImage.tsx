import { useRef, useState } from "react";
import { createPortal } from "react-dom";
import axios from "axios";

import { useDialogKeys } from "../../hooks/useDialogKeys";
import { linkTuru, yerelYolaCevir } from "../../lib/chatLink";
import { useLang } from "../../lib/i18n";
import { backendBase, isReplyBusy, REMOTE_BASE, resetChatMediaForTests, retryMedia, useChatMedia } from "../../lib/chatMedia";

/**
 * An image in a message. Only `gamachine-file:<id>` loads: the id names a copy the
 * `show_image` tool stored for this chat, fetched through the backend as a blob (the
 * CSP allows `img-src blob:` and nothing remote). A local path or an http(s) address is
 * never loaded: it shows a chip saying the image was not shown through the image tool.
 */

const FILE_SRC = /^gamachine-file:([A-Za-z0-9-]{8,64})$/;
/** One reply frame of the browser remote carries ~520 KB of image; the route re-encodes to fit. */
const REMOTE_MAX_BYTES = 480000;
export const resetChatImagesForTests = resetChatMediaForTests;

async function loadImage(id: string): Promise<Blob> {
  const base = await backendBase();
  const remote = base.startsWith(REMOTE_BASE);
  const query = remote ? `?max_bytes=${REMOTE_MAX_BYTES}` : "";
  const request = async () => {
    const res = await axios.get(`${base}/chat-files/${id}${query}`, { responseType: "blob" });
    return res.data as Blob;
  };
  return remote ? retryMedia(request, isReplyBusy) : request();
}

const Chip = ({ name, reason }: { name: string; reason: string }) => {
  const { t } = useLang();
  return <span className="chip-file chat-img-chip">{t("chat.image.chip", { name })} · {reason}</span>;
};

/**
 * Every enlarged chat image, the agent's and the user's own. Portalled to <body>: drawn inside
 * the thread, an ancestor became the containing block of `position: fixed`, so the picture was
 * clipped to the thread and the header covered the close button (8 Nov 2026).
 */
export const ImageLightbox = ({ url, label, onClose }: { url: string; label: string; onClose: () => void }) => {
  const { t } = useLang();
  const closeRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  useDialogKeys(panelRef, closeRef, onClose);
  return createPortal(
    <div ref={panelRef} className="chat-img-lightbox" role="dialog" aria-modal="true" aria-label={label}
      onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <button ref={closeRef} type="button" className="chat-img-close" aria-label={t("chat.image.close")} onClick={onClose}>×</button>
      <img src={url} alt={label} />
    </div>,
    document.body,
  );
};

const StoredImage = ({ id, alt }: { id: string; alt: string }) => {
  const { t } = useLang();
  // show_image can request a resized rendition on remote; file cards need the original.
  const [attempt, setAttempt] = useState(0);
  const state = useChatMedia(id, loadImage, attempt, `shown:${id}`);
  const [open, setOpen] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  const name = alt || id.slice(0, 8);
  const close = () => {
    setOpen(false);
    opener.current?.focus();
  };

  if (state && "reason" in state) {
    return <>
      <Chip name={name} reason={t(state.reason === "notFound" ? "chat.image.notFound" : "chat.image.failed")} />
      {isReplyBusy(state) && (
        <button type="button" onClick={() => setAttempt((value) => value + 1)}>{t("chat.pdf.retry")}</button>
      )}
    </>;
  }
  const url = state && "url" in state ? state.url : null;
  return (
    <figure className="chat-img">
      {url ? (
        <button ref={opener} type="button" aria-label={t("chat.image.chip", { name })} onClick={() => setOpen(true)}>
          <img src={url} alt={alt} />
        </button>
      ) : (
        <span className="chat-img-ph" role="status" aria-label={t("chat.image.loading")} />
      )}
      {alt && <figcaption>{alt}</figcaption>}
      {open && url && <ImageLightbox url={url} label={name} onClose={close} />}
    </figure>
  );
};

export const ChatFileImage = ({ src, alt }: { src?: string; alt?: string }) => {
  const { t } = useLang();
  const href = (src ?? "").trim();
  const label = (alt ?? "").trim();
  const id = FILE_SRC.exec(href)?.[1];
  if (id) return <StoredImage key={id} id={id} alt={label} />;
  let name = label;
  if (/^https?:/i.test(href)) {
    try { name = new URL(href).host; } catch { /* keep the alt text */ }
  } else if (linkTuru(href) === "yerel-dosya") {
    name = yerelYolaCevir(href).split(/[\\/]/).filter(Boolean).pop() || label;
  }
  return <Chip name={name} reason={t("chat.image.useTool")} />;
};
