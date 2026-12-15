import type { UserFileAttachment } from '../hooks/home/useChat'
import { UPLOAD_TOTAL_MAX } from './remote/transport'

type ChatContent = {
  message: string
  images?: string[]
  videos?: unknown[]
  files?: UserFileAttachment[]
}

const minimumRequestFields = {
  conversation_id: 0,
  user_id: 0,
  language: '',
  editor_code: '',
  thinking_level: '',
  generation_mode: '',
  generation_confirmed: false,
  effort_level: '',
  ultracode: true,
  origin: 'user',
}

// The composer can measure a lower bound before the chat hook adds turn context.
export function serializeChatRequest(content: ChatContent, fields = minimumRequestFields): string {
  const { message, images, videos, files } = content
  return JSON.stringify({ ...fields, message, images, videos, ...(files?.length ? { files } : {}) })
}

export type PhoneChatSizeError =
  | 'composer.phoneBodyLimit'
  | 'composer.phoneBodyFiles'
  | 'composer.phoneBodyImages'
  | 'composer.phoneBodyVideos'

export function phoneChatSizeError(bodyBytes: number, { files, videos, images }: ChatContent): PhoneChatSizeError {
  let excess = bodyBytes - UPLOAD_TOTAL_MAX
  for (const [key, value] of [
    ['composer.phoneBodyFiles', files],
    ['composer.phoneBodyVideos', videos],
    ['composer.phoneBodyImages', images],
  ] as const) {
    if (!value?.length) continue
    excess -= new Blob([JSON.stringify(value)]).size
    if (excess <= 0) return key
  }
  return 'composer.phoneBodyLimit'
}
