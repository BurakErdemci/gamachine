import axios from "axios";
import { ChevronLeft, ChevronRight, Loader2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { backendBase, fileStatus, useChatMedia } from "../../lib/chatMedia";
import { useLang } from "../../lib/i18n";
import { ChatFileDialog } from "./ChatFileDialog";

type PreviewFailure = "encrypted" | "unavailable" | "busy";
type PdfInfo = { pages: number } | { failure: PreviewFailure };
type PreviewProps = {
  id: string;
  name: string;
  remote: boolean;
  onSave: () => void;
  saveDisabled: boolean;
  saveError: string | null;
};

const BUSY_STATUS = 503;
const BUSY_RETRIES = 3;
const BUSY_DELAY_MS = 1000;
const REMOTE_MAX_BYTES = 480000;

async function retryBusy<T>(request: () => Promise<T>): Promise<T> {
  for (let retries = 0; ; retries += 1) {
    try {
      return await request();
    } catch (error) {
      if (fileStatus(error) !== BUSY_STATUS || retries === BUSY_RETRIES) throw error;
      await new Promise((resolve) => setTimeout(resolve, BUSY_DELAY_MS));
    }
  }
}

function pdfFailure(status: number | undefined): PreviewFailure {
  return status === BUSY_STATUS ? "busy" : "unavailable";
}

async function loadPdfInfo(id: string): Promise<PdfInfo> {
  const base = await backendBase();
  try {
    return await retryBusy<PdfInfo>(async () => {
      const { data } = await axios.get(`${base}/chat-files/${id}/pdf`);
      if (data?.error === "busy") throw { status: BUSY_STATUS };
      if (data?.error === "encrypted") return { failure: "encrypted" };
      return Number.isSafeInteger(data?.pages) && data.pages > 0
        ? { pages: data.pages }
        : { failure: "unavailable" };
    });
  } catch (error) {
    return { failure: pdfFailure(fileStatus(error)) };
  }
}

function usePdfPage(id: string, page: number | null, width: number, remote: boolean, attempt = 0) {
  const load = useCallback(async (fileId: string): Promise<Blob> => {
    const base = await backendBase();
    const maxBytes = remote ? `&max_bytes=${REMOTE_MAX_BYTES}` : "";
    const url = `${base}/chat-files/${fileId}/pdf/${page}?width=${width}${maxBytes}`;
    return retryBusy(async () => {
      const { data } = await axios.get<Blob>(url, { responseType: "blob" });
      if (data?.type !== "image/jpeg") throw new Error("Expected a PDF page JPEG");
      return data;
    });
  }, [page, width, remote]);

  // Chat file IDs are alphanumeric with hyphens. A rendition can never use an original's key.
  const key = page === null ? null : `pdf:${id}:${page}:${width}`;
  return useChatMedia(page === null ? null : id, load, attempt, key);
}

function PreviewError({ failure, onRetry }: { failure: PreviewFailure; onRetry: () => void }) {
  const { t } = useLang();
  return (
    <div className="chat-pdf-error">
      <span className="chat-file-media-error" role="alert">{t(`chat.pdf.${failure}`)}</span>
      {failure === "busy" && <button type="button" onClick={onRetry}>{t("chat.pdf.retry")}</button>}
    </div>
  );
}

function PreviewLoading() {
  const { t } = useLang();
  return (
    <span className="chat-pdf-loading" role="status" aria-label={t("chat.file.mediaLoading")}>
      <Loader2 size={20} className="animate-spin" aria-hidden="true" />
    </span>
  );
}

export function ChatPdfPreview(props: PreviewProps) {
  const { id, name, remote } = props;
  const { t } = useLang();
  const [visible, setVisible] = useState(false);
  const [info, setInfo] = useState<PdfInfo | null>(null);
  const [infoAttempt, setInfoAttempt] = useState(0);
  const [pageAttempt, setPageAttempt] = useState(0);
  const [open, setOpen] = useState(false);
  const frame = useRef<HTMLDivElement>(null);
  const opener = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (visible || !frame.current) return;
    if (typeof IntersectionObserver !== "function") {
      setVisible(true);
      return;
    }
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) {
        observer.disconnect();
        setVisible(true);
      }
    });
    observer.observe(frame.current);
    return () => observer.disconnect();
  }, [visible]);

  useEffect(() => {
    if (!visible) return;
    let live = true;
    loadPdfInfo(id).then((result) => {
      if (live) setInfo(result);
    });
    return () => { live = false; };
  }, [id, visible, infoAttempt]);

  const pages = info && "pages" in info ? info.pages : null;
  const preview = usePdfPage(id, pages === null ? null : 1, remote ? 800 : 1000, remote, pageAttempt);
  const close = useCallback(() => {
    setOpen(false);
    opener.current?.focus();
  }, []);

  if (info && "failure" in info) {
    return <PreviewError failure={info.failure} onRetry={() => {
      setInfo(null);
      setInfoAttempt((attempt) => attempt + 1);
    }} />;
  }
  if (preview && "reason" in preview) {
    return <PreviewError failure={pdfFailure(preview.status)} onRetry={() => setPageAttempt((attempt) => attempt + 1)} />;
  }

  return (
    <>
      <div ref={frame} className="chat-file-media chat-pdf-frame">
        {preview && "url" in preview && pages !== null ? (
          <>
            <button ref={opener} type="button" className="chat-pdf-open" aria-haspopup="dialog"
              aria-label={t("chat.pdf.open", { name })} onClick={() => setOpen(true)}>
              <img src={preview.url} alt="" />
            </button>
            <span className="chat-pdf-count">
              {t(pages === 1 ? "chat.pdf.onePage" : "chat.pdf.manyPages", { count: pages })}
            </span>
          </>
        ) : <PreviewLoading />}
      </div>
      {open && pages !== null && <PdfDialog {...props} pages={pages} onClose={close} />}
    </>
  );
}

function PdfDialog({ id, name, remote, onSave, saveDisabled, saveError, pages, onClose }:
  PreviewProps & { pages: number; onClose: () => void }) {
  const { t } = useLang();
  const [page, setPage] = useState(1);
  const [zoomed, setZoomed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [shownPage, setShownPage] = useState<number | null>(null);
  const viewport = useRef<HTMLDivElement>(null);
  const width = remote ? 1200 : 1600;
  const requested = usePdfPage(id, page, width, remote, attempt);
  const ready = requested && "url" in requested ? requested : null;
  const previous = usePdfPage(id, shownPage, width, remote);
  const displayed = ready ?? (previous && "url" in previous ? previous : null);
  const failure = requested && "reason" in requested ? pdfFailure(requested.status) : null;
  const loading = !requested;

  // Keep the displayed rendition pinned during a page change. Only the next page is prefetched.
  usePdfPage(id, ready && page < pages ? page + 1 : null, width, remote);
  useEffect(() => {
    if (ready) setShownPage(page);
  }, [page, ready]);
  useEffect(() => {
    if (shownPage !== null && viewport.current) {
      viewport.current.scrollTop = 0;
      viewport.current.scrollLeft = 0;
    }
  }, [shownPage]);

  const move = useCallback((offset: number) => {
    setPage((current) => Math.max(1, Math.min(pages, current + offset)));
  }, [pages]);
  const navigate = useCallback((event: KeyboardEvent) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    switch (event.key) {
      case "ArrowLeft":
      case "PageUp":
        move(-1);
        break;
      case "ArrowRight":
      case "PageDown":
        move(1);
        break;
      case "Home":
        setPage(1);
        break;
      case "End":
        setPage(pages);
        break;
      default:
        return;
    }
    event.preventDefault();
    event.stopImmediatePropagation();
  }, [move, pages]);

  return (
    <ChatFileDialog name={name} pdf onSave={onSave} onClose={onClose} saveDisabled={saveDisabled} onKeyDown={navigate}
      actions={<button type="button" onClick={() => setZoomed((value) => !value)}>
        {t(zoomed ? "chat.pdf.fit" : "chat.pdf.zoom")}
      </button>}>
      <div className="chat-pdf-pages">
        <button type="button" disabled={page === 1} onClick={() => move(-1)}>
          <ChevronLeft size={16} aria-hidden="true" /> {t("chat.pdf.previous")}
        </button>
        <span aria-live="polite">{page} / {pages}</span>
        <button type="button" disabled={page === pages} onClick={() => move(1)}>
          {t("chat.pdf.next")} <ChevronRight size={16} aria-hidden="true" />
        </button>
      </div>
      {failure && <PreviewError failure={failure} onRetry={() => setAttempt((value) => value + 1)} />}
      {saveError && <div className="chat-file-media-error chat-pdf-error" role="alert">{saveError}</div>}
      <div className="chat-pdf-stage">
        <div ref={viewport} className={zoomed ? "chat-pdf-viewport is-zoomed" : "chat-pdf-viewport"}
          aria-busy={loading} tabIndex={0}>
          {displayed && <img src={displayed.url} alt={t("chat.pdf.page", { page: ready ? page : shownPage ?? page })} />}
        </div>
        {loading && <PreviewLoading />}
      </div>
    </ChatFileDialog>
  );
}
