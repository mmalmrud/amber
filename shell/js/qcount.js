// impl-notes: how many tracks the user has queued (origin "queue") in a source's last known queue payload: the count on NOW's QUEUE button.
import { store } from './store.js';
import { t } from './i18n.js';

export const queuedCount = src => (store.queues[src]?.upcoming || []).filter(i => i.origin === 'queue').length;
export const queueLabel = src => { const n = queuedCount(src); return n ? t('QUEUE') + ' ' + n : t('QUEUE'); };
