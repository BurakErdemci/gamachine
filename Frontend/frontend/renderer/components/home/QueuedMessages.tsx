import React from 'react';
import { ZoomableImage } from './ZoomableImage';
import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';
import type { QueuedView } from '../../hooks/home/useTurnQueue';

/** "1st", "2nd", "3rd", "11th"; Turkish writes "1.". */
export const ordinal = (n: number, lang: string) => {
  if (lang === 'tr') return `${n}.`;
  const tens = n % 100;
  const suffix = tens >= 11 && tens <= 13 ? 'th' : ({ 1: 'st', 2: 'nd', 3: 'rd' } as Record<number, string>)[n % 10] ?? 'th';
  return `${n}${suffix}`;
};

const ClockIc = () => <svg className="ic" viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="7" /><path d="M10 6v4.3l2.8 1.8" /></svg>;

/**
 * Messages waiting for the running turn, drawn where the user wrote them: their own bubble,
 * dimmed, with its place in line and one action, "Remove from queue" (INFO_DESIGN.md C1).
 */
export const QueuedMessages = ({ items, onRemove }: {
  items: QueuedView[];
  onRemove: (item: QueuedView) => void;
}) => {
  const { t, lang } = useLang();
  if (items.length === 0) return null;
  return (
    <div className="queued-flow" data-testid="queued-messages">
      {items.map((item, index) => (
        <React.Fragment key={item.client_id}>
          <article className="msg msg-user is-queued" data-role="user" data-testid="queued-message">
            <div className="msg-who">{t('msg.you')}</div>
            <div className="msg-body">
              {item.images && item.images.length > 0 && (
                <div className="msg-images">
                  {item.images.map((img, i) => (
                    <ZoomableImage key={i} src={img} name={t('chat.image.attachment', { n: i + 1 })} />
                  ))}
                </div>
              )}
              <div className="msg-user-text"><p>{stripBidi(item.text) || t('queue.attachmentsOnly')}</p></div>
            </div>
          </article>
          <div className="queued-tag" data-testid="queued-tag">
            <ClockIc />
            <b>{item.state === 'posting' ? t('queue.posting')
              : items.length > 1 ? t('queue.queuedN', { n: ordinal(index + 1, lang) }) : t('queue.title')}</b>
            {item.state === 'waiting' && (
              <button type="button" className="queued-x" data-testid="queued-remove" onClick={() => onRemove(item)}>
                {t('queue.delete')}
              </button>
            )}
          </div>
        </React.Fragment>
      ))}
    </div>
  );
};
