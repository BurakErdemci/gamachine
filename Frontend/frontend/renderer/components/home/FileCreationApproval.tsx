import { useLang } from '../../lib/i18n';
import { CheckCircle2, FileCode, SkipForward, XCircle, Eye } from 'lucide-react';
import { ApprovalCard, CheckIcon } from './ApprovalCard';
import { RiskReasonLine } from './RiskReasonLine';
import { useEffect, useRef } from 'react';
import { useFileProgress, type FileProgress, type FileResult } from '../../lib/fileCards';
import { publishPendingChange } from '../../lib/pendingChange';

export interface PendingFile {
  name: string;
  code: string;
  suggestedPath: string;
  originalCode?: string;
}

interface FileCreationApprovalProps {
  progress?: FileProgress;
  files: PendingFile[];
  /**
   * `true` = dosya GERÇEKTEN yazıldı/onay iletildi. Yalnız `true` dönerse kart
   * dosyayı "oluşturuldu" sayar.
   *
   * Neden `Promise<void>` değil (ölçüldü 2026-07-29): tek sinyal istisnaydı ve
   * asıl yazma yolu HİÇ throw etmiyor — `ipc.invoke('write-file')`
   * `{success:false, error}` dönüyor (main/background.ts:397-418). Yani
   * `.catch()` hiç ateşlenmiyordu ve reddedilen dosya "İşlem Tamamlandı"
   * kartında oluşturulmuş gibi listeleniyordu.
   */
  onAcceptOne: (file: PendingFile) => Promise<boolean>;
  onSkipOne: (file: PendingFile) => void;
  /** Local writes report each result. A gate can only acknowledge the whole request. */
  onAcceptAll: (files: PendingFile[]) => Promise<boolean | boolean[]>;
  /** Kararlar bittikten SONRA kartı kapatır ("Kapat"). Bir karar DEĞİLDİR. */
  onDone: () => void;
  /** All selected files were written. The caller can fold the card into a line listing the writes. */
  onAllWritten?: (names: string[]) => void;
  /**
   * Kullanıcı karar vermeden kartı kapattı ("İptal") — bu bir KARARDIR.
   *
   * Neden `onDone`'dan ayrı (ölçüldü 2026-07-29, iki-varyant turu): tek prop iki
   * zıt anlamı taşıyordu. Çağıran taraf `onDone`'u "akış kendiliğinden kapandı"
   * diye okuyup bastırılan kararı SESSİZ geçiyordu; aynı sessizlik "İptal"e
   * basan kullanıcıya da uygulanınca, onay uçuştayken basılan İptal hiçbir iz
   * bırakmadan yutuluyordu — `stale-decision-latch` sınıfının sessiz biçimi.
   *
   * Opsiyonel ve varsayılanı `onDone`: mevcut çağıranlar (ChatPanel'in sohbet
   * akışı) davranışlarını aynen koruyor, ayrımı yalnız ihtiyacı olan taraf yapar.
   */
  onCancel?: () => void;
  onOpenFile?: (path: string) => void;
  autoAccept?: boolean;
  setDiffFile: (file: PendingFile | null) => void;
  /** Why balanced mode stopped here; absent for auto/step cards. */
  riskReason?: string;
  riskDetail?: string;
  /** A paired phone can decide this card too. */
  phonePaired?: boolean;
}

export const FileCreationApproval = ({
  files,
  progress,
  onAcceptOne,
  onSkipOne,
  onAcceptAll,
  onDone,
  onAllWritten,
  onCancel,
  onOpenFile,
  autoAccept,
  setDiffFile,
  riskReason,
  riskDetail,
  phonePaired,
}: FileCreationApprovalProps) => {
  const { t } = useLang();
  const [{ current: currentIdx, results, busy: processing, bulkFailed }, store] = useFileProgress(progress);
  const remaining = files.filter((_, i) => !results[i]).length;
  const allDone = bulkFailed || remaining === 0;

  // Dosya değiştiğinde ana editörü güncelle
  useEffect(() => {
    if (!allDone && files[currentIdx]) {
      setDiffFile(files[currentIdx]);
    }
    return () => setDiffFile(null);
  }, [currentIdx, allDone, files]);

  useEffect(() => {
    if (autoAccept && !allDone && !processing && files.length > 0) {
      handleAcceptAll();
    }
  }, [autoAccept]);

  const finish = (next: FileResult[]) => {
    const current = files.findIndex((_, i) => !next[i]);
    const written = files.filter((_, i) => next[i] === 'written');
    if (current < 0 && !next.includes('failed') && written.length && onAllWritten) {
      onAllWritten(written.map(f => f.name));
      return;
    }
    store.update({ results: next, current, busy: false, bulkFailed: false });
  };

  const handleAccept = async (idx: number) => {
    if (!files[idx] || store.read().busy || results[idx]) return;
    store.update({ busy: true });
    const ok = await onAcceptOne(files[idx]).catch(err => { console.error(err); return false; });
    const next = [...results];
    next[idx] = ok ? 'written' : 'failed';
    finish(next);
  };

  const handleSkip = (idx: number) => {
    if (!files[idx] || results[idx]) return;
    // Let the MCP gate report a suppressed skip while a write is in flight.
    onSkipOne(files[idx]);
    if (store.read().busy) return;
    const next = [...results];
    next[idx] = 'skipped';
    finish(next);
  };

  // The workspace's Kod tab shows the file on screen with its own Accept / Reject strip. It gets
  // THESE handlers (apply / skip the file on screen), through a ref so the strip always calls
  // the current closure; the decision logic is not copied anywhere (lib/pendingChange.ts).
  const decideRef = useRef({ accept: () => {}, reject: () => {} });
  const withdraw = useRef<(() => void) | null>(null);
  decideRef.current = {
    accept: () => { void handleAccept(currentIdx); },
    reject: () => handleSkip(currentIdx),
  };
  useEffect(() => {
    const file = files[currentIdx];
    if (allDone || !file) return;
    withdraw.current = publishPendingChange({
      id: `create:${currentIdx}:${file.suggestedPath}`,
      name: file.name,
      path: file.suggestedPath,
      original: file.originalCode ?? '',
      modified: file.code,
      accept: () => decideRef.current.accept(),
      reject: () => decideRef.current.reject(),
      busy: processing,
    });
  }, [currentIdx, allDone, files, processing]);
  useEffect(() => () => withdraw.current?.(), [currentIdx, allDone, files]);

  const handleAcceptAll = async () => {
    if (store.read().busy) return;
    const selected = files.map((_, i) => i).filter(i => !results[i] || results[i] === 'failed');
    if (!selected.length) return;
    store.update({ busy: true });
    const ok = await onAcceptAll(selected.map(i => files[i])).catch(err => { console.error(err); return false; });
    if (ok === false) {
      store.update({ busy: false, bulkFailed: true });
      return;
    }
    const next = [...results];
    selected.forEach((i, j) => { next[i] = ok === true || ok[j] ? 'written' : 'failed'; });
    finish(next);
  };

  if (allDone) {
    const createdFiles = files.filter((_, i) => results[i] === 'written');
    const failedFiles = files.filter((_, i) => results[i] === 'failed');
    // Tek bir başarısızlık bile "İşlem Tamamlandı" başlığını hak etmiyor:
    // kullanıcının o başlıktan çıkardığı sonuç "dosyalar diskte" oluyor.
    const hasFailure = bulkFailed || failedFiles.length > 0;
    // The decided record (mockup: a compact log line with the stamp). Only a fully written
    // set earns the "approved / done" stamp; any failure is a plain record without one.
    return (
      <ApprovalCard
        kind="create"
        testId="create-approval"
        state={hasFailure ? 'failed' : 'approved'}
        title={hasFailure ? t('approval.failed') : t('approval.done')}
        name={files.length === 1 ? t('card.nameCreateOne', { ad: files[0].name }) : t('card.nameCreate', { sayi: files.length })}
        body={(
          <ul className="approval-files">
            {createdFiles.map((file) => (
              <li key={file.suggestedPath} data-file-state="written">
                <FileCode size={14} aria-hidden="true" />
                <span>{file.name}</span>
              </li>
            ))}
            {failedFiles.map((file) => (
              <li key={`failed-${file.suggestedPath}`} data-file-state="failed">
                <XCircle size={14} aria-hidden="true" />
                <span>{file.name}</span>
              </li>
            ))}
            {bulkFailed && (
              <li data-file-state="unknown"><span>{t('approval.verifyTree')}</span></li>
            )}
          </ul>
        )}
        dismiss={<>
          {hasFailure && progress && !onCancel && <button type="button" disabled={processing} onClick={handleAcceptAll} className="btn btn-primary">{t('approval.approveAll')}</button>}
          <button type="button" disabled={processing} onClick={onDone} className="btn btn-ghost">{t('approval.close')}</button>
        </>}
      />
    );
  }

  return (
    <ApprovalCard
      kind="create"
      testId="create-approval"
      who={t('approval.title')}
      name={files.length === 1 ? t('card.nameCreateOne', { ad: files[0].name }) : t('card.nameCreate', { sayi: files.length })}
      sentence={<span className="num">{remaining} {t('approval.pending')}</span>}
      why={riskReason ? <RiskReasonLine reason={riskReason} detail={riskDetail} /> : undefined}
      phoneHint={phonePaired}
      body={(
        <ul className="approval-files custom-scrollbar">
          {files.map((file, i) => {
            const fileState = results[i] ?? 'pending';
            const isDone = fileState === 'written';
            const isSkipped = fileState === 'skipped';
            const isFailed = fileState === 'failed';
            const isPending = fileState === 'pending';
            const isActive = i === currentIdx;

            return (
              <li
                key={i}
                data-file-state={fileState}
                data-active={isActive || undefined}
                onClick={() => isPending && !processing && store.update({ current: i })}
                className="approval-file"
              >
                {isDone ? <CheckCircle2 size={14} aria-hidden="true" /> :
                 isFailed ? <XCircle size={14} aria-hidden="true" /> :
                 isSkipped ? <SkipForward size={14} aria-hidden="true" /> :
                 <FileCode size={14} aria-hidden="true" />}
                <span className="approval-file-name">{file.name}</span>

                {isPending && isActive && (
                  <span className="approval-file-acts">
                    {/* Yalnız ikon taşıyan bir butonun erişilebilir adı yoktu:
                        ekran okuyucuda adsız, testte de seçilemez durumdaydı —
                        bu yüzden "atla" yolu hiç ölçülememişti (2026-07-29). */}
                    <button
                      type="button"
                      onClick={(e) => { e.stopPropagation(); handleSkip(i); }}
                      aria-label={t('approval.skip')}
                      title={t('approval.skip')}
                      className="icon-btn approval-file-skip"
                    >
                      <SkipForward size={14} aria-hidden="true" />
                    </button>
                    <button
                      type="button"
                      onClick={(e) => { e.stopPropagation(); handleAccept(i); }}
                      className="btn btn-ghost approval-file-apply"
                    >
                      {t('approval.apply')}
                    </button>
                  </span>
                )}

                {isPending && !isActive && (
                  <Eye size={14} className="approval-file-peek" aria-hidden="true" />
                )}
              </li>
            );
          })}
        </ul>
      )}
      actions={(
        <>
          <button type="button" onClick={handleAcceptAll} disabled={processing} className="btn btn-primary">
            <CheckIcon />
            <span>{t('approval.approveAll')}</span>
          </button>
          {/* "İptal" bir KARARDIR — `onDone` ("Kapat") ile aynı şey değil. */}
          <button type="button" disabled={processing && !onCancel} onClick={onCancel ?? onDone} className="btn btn-ghost">
            {t('approval.cancel')}
          </button>
        </>
      )}
    />
  );
};
