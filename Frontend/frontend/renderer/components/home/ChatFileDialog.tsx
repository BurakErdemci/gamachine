import { useEffect, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Download, X } from "lucide-react";
import { useLang } from "../../lib/i18n";

type ChatFileDialogProps = {
  name: string;
  onSave: () => void;
  onClose: () => void;
  saveDisabled?: boolean;
  actions?: ReactNode;
  children: ReactNode;
  model?: boolean;
  pdf?: boolean;
  onKeyDown?: (event: KeyboardEvent) => void;
};

export function ChatFileDialog({
  name, onSave, onClose, saveDisabled, actions, children, model, pdf, onKeyDown,
}: ChatFileDialogProps) {
  const { t } = useLang();
  const panelRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    closeRef.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopImmediatePropagation();
        onClose();
        return;
      }
      if (event.key !== "Tab") {
        onKeyDown?.(event);
        return;
      }

      const panel = panelRef.current;
      if (!panel) return;
      const controls = Array.from(panel.querySelectorAll<HTMLElement>(
        'a[href], button, input, select, textarea, [tabindex]',
      )).filter((element) => element.tabIndex >= 0 && !element.matches(":disabled"));
      const first = controls[0];
      const last = controls[controls.length - 1];
      const active = document.activeElement;
      if (!panel.contains(active) || active === (event.shiftKey ? first : last)) {
        event.preventDefault();
        (event.shiftKey ? last : first)?.focus();
      }
    };
    document.addEventListener("keydown", onKey, true);
    return () => document.removeEventListener("keydown", onKey, true);
  }, [onClose, onKeyDown]);

  return createPortal(
    <div
      className={model ? "chat-file-dialog is-model" : pdf ? "chat-file-dialog is-pdf" : "chat-file-dialog"}
      role="dialog"
      aria-modal="true"
      aria-label={name}
      onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}
    >
      <div className="chat-file-dialog-panel" ref={panelRef}>
        <header className="chat-file-dialog-head">
          <span className="chat-file-dialog-name" title={name}>{name}</span>
          <div className="chat-file-dialog-actions">
            {actions}
            <button type="button" disabled={saveDisabled} onClick={onSave}>
              <Download size={13} aria-hidden="true" />
              {t("chat.file.save")}
            </button>
            <button
              ref={closeRef}
              type="button"
              className="chat-file-dialog-close"
              aria-label={t("chat.file.close")}
              onClick={onClose}
            >
              <X size={16} aria-hidden="true" />
            </button>
          </div>
        </header>
        {children}
      </div>
    </div>,
    document.body,
  );
}
