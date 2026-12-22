import React from 'react';
import { useFileProgress, type FileProgress } from '../../lib/fileCards';
import { useLang } from '../../lib/i18n';
import { ApprovalCard, ApprovalWhy, CheckIcon } from './ApprovalCard';
import { RiskReasonLine } from './RiskReasonLine';

interface FileDeleteApprovalProps {
  path: string;
  progress?: FileProgress;
  lockWhileConfirming?: boolean;
  onConfirm: () => Promise<void>;
  onCancel: () => void;
  /** Why balanced mode stopped here; absent for auto/step cards. */
  riskReason?: string;
  riskDetail?: string;
  /** A paired phone can decide this card too. */
  phonePaired?: boolean;
}

/** "Delete <file>?" on the mockup's approval card; the path stays visible in full. */
export const FileDeleteApproval: React.FC<FileDeleteApprovalProps> = ({
  path,
  progress,
  lockWhileConfirming = false,
  onConfirm,
  onCancel,
  riskReason,
  riskDetail,
  phonePaired,
}) => {
  const { t } = useLang();
  const fileName = path.split('/').pop() || path;
  const [{ busy }, store] = useFileProgress(progress);
  const confirm = async () => {
    if (!lockWhileConfirming) return onConfirm();
    if (store.read().busy) return;
    store.update({ busy: true });
    try { await onConfirm(); }
    finally { store.update({ busy: false }); }
  };

  return (
    <ApprovalCard
      kind="delete"
      testId="delete-approval"
      who={t('deleteApproval.title')}
      name={t('card.nameDelete', { ad: fileName })}
      sentence={<>"<code>{fileName}</code>" {t('deleteApproval.confirm')}</>}
      // Risk line first when balanced mode raised the card; the warning always (see CommandApproval).
      why={riskReason ? (
        <>
          <RiskReasonLine reason={riskReason} detail={riskDetail} />
          <ApprovalWhy secondary>{t('deleteApproval.warning')}</ApprovalWhy>
        </>
      ) : <ApprovalWhy>{t('deleteApproval.warning')}</ApprovalWhy>}
      body={<p className="approval-path">{path}</p>}
      phoneHint={phonePaired}
      actions={(
        <>
          <button type="button" onClick={confirm} aria-disabled={busy || undefined} className="btn btn-primary">
            <CheckIcon />
            <span>{t('deleteApproval.yes')}</span>
          </button>
          <button type="button" onClick={() => { if (!store.read().busy) onCancel(); }} aria-disabled={busy || undefined} className="btn btn-ghost">
            {t('deleteApproval.cancel')}
          </button>
        </>
      )}
    />
  );
};
