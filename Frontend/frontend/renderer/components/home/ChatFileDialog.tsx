import { useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Download, X } from "lucide-react";
import { useDialogKeys } from "../../hooks/useDialogKeys";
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

  useDialogKeys(panelRef, closeRef, onClose, onKeyDown);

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
