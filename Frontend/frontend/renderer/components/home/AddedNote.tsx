import React from 'react';
import { useLang } from '../../lib/i18n';
import { stripBidi } from '../../lib/modelText';

/** What the app itself put under a brief: folded, because it is meant for the helper, but never left out. */
export const AddedNote: React.FC<{ text: string }> = ({ text }) => {
  const { t } = useLang();
  return text ? <details className="brief-added" data-testid="brief-added"><summary>{t('crewView.added')}</summary><p>{stripBidi(text)}</p></details> : null;
};
