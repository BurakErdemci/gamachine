import { describe, it, expect } from 'vitest'
import {
  ALLOWED_INVOKE_CHANNELS,
  assertAllowedInvokeChannel,
} from '../main/helpers/ipc-whitelist'

describe('IPC Whitelist — izinli kanallar', () => {
  const fileChannels = [
    'get-backend-base-url',
    'open-file-dialog',
    'open-folder-dialog',
    'read-directory',
    'read-file',
    'write-file',
    'file-exists',
  ]

  for (const ch of fileChannels) {
    it(`dosya kanalı geçer: ${ch}`, () => {
      expect(() => assertAllowedInvokeChannel(ch)).not.toThrow()
    })
  }

  it('app-token-get kanalı geçer', () => {
    expect(() => assertAllowedInvokeChannel('app-token-get')).not.toThrow()
  })
})

describe('IPC Whitelist — izinsiz kanallar engellenir', () => {
  const blockedChannels = [
    'exec',
    'shell',
    'eval',
    '../../../etc/passwd',
    'read-file; rm -rf /',
    'session-get\0malicious',
    '',
    'OPEN-FILE-DIALOG',          // büyük harf farkı
    'open_file_dialog',          // alt çizgi
    'write-file-extra',          // prefix match değil, tam eşleşme
    'session',
    'session-get',
    'session-set',
    'session-clear',
    'get',
    'node:fs',
  ]

  for (const ch of blockedChannels) {
    it(`engellenir: "${ch}"`, () => {
      expect(() => assertAllowedInvokeChannel(ch)).toThrow('IPC channel izinsiz')
    })
  }
})

describe('IPC Whitelist — Set doğruluğu', () => {
  // Sayı bilerek sabit: yeni bir IPC kanalı yüzeyi genişletiyor ve bu test
  // patlamadan kimse fark etmiyor. 24 → 26, 31 Ağu 2026: Docker modunda
  // çalışma alanı yolunun iki yönde çevrilmesi için eklendi
  // ('backend-workspace-path', 'host-workspace-path'). İkisi de saf eşleme,
  // dosya sistemine dokunmuyor ve ana süreçten dışarı veri sızdırmıyor.
  //
  // 26 → 27, 31 Ağu 2026: 3D model önizleme için 'read-model-file' eklendi.
  // Bu kanal dosya sistemine DOKUNUYOR, o yüzden metin okuma kapısının tüm
  // kapılarını (kapsama, ADS, sabit bağ, fd/inode doğrulaması) paylaşıyor ve
  // üstüne kendi uzantı beyaz listesi (MODEL_FILE_EXTENSIONS) ile kendi boyut
  // tavanı (MODEL_MAX_BYTES) var — yani yüzey model dosyalarıyla sınırlı.
  //
  // 27 → 28, 2 Eyl 2026: görsel önizleme için 'read-image-file' eklendi. O da
  // dosya sistemine dokunuyor ama YENİ bir kapı açmıyor: model kanalının kapı
  // zincirini, uçuştaki okuma bütçesini ve karar fonksiyonunu aynen paylaşıyor;
  // yalnız beyaz listesi (IMAGE_FILE_EXTENSIONS) ve tavanı (IMAGE_MAX_BYTES)
  // kendine ait, yani yüzey tarayıcının çözebildiği görsel biçimleriyle sınırlı.
  //
  // 28 → 29, 25 Eyl 2026: 'approval-mode-set' eklendi. Küresel onay modunu
  // (auto/step) yalnız uygulama arayüzü değiştirebilsin diye yazma ana süreçten
  // geçiyor; backend'e giden UI sırrı renderer'a hiç verilmiyor.
  //
  // 29 -> 30, 26 Sep 2026: 'notify' (desktop notifications for background
  // chats). It touches no file and returns no data: the main process shows a
  // title and a body after checking the payload's shape, and on click sends
  // back only the conversation id it was given (see helpers/notify.ts).
  //
  // 30 -> 31, 28 Sep 2026: 'remote-control' (phone remote control settings).
  // Every /remote/* call goes through it so the UI secret needed by enable,
  // pair/start, pair/approve and the relay URL stays in the main process; the
  // action is one of a fixed table (helpers/remote-control.ts) and the path is
  // never taken from the renderer.
  // 31 -> 32: bundled appearance settings can select one of three zoom factors.
  //
  // 32 -> 33, 2 Oct 2026: 'profile-reset' (Settings > Account > Reset statistics).
  // POST /profile/reset needs the UI secret, so it goes through the main process
  // like 'approval-mode-set'; the handler takes no argument from the renderer.
  // 33 -> 35, 2 Oct 2026: 'workspace-info' inspects trusted project folders;
  // 'open-unity-hub' opens only a locally discovered Unity Hub installation.
  // 35 -> 36: computer-use keeps daemon ownership and approval secrets in main.
  // 36 -> 37: computer-use-live carries the live view, the indicator and Stop.
  // 37 -> 33: project memory import/export and two unused file channels removed.
  // 33 -> 34: 'authorize-workspace' asks the native Yetkilendir box for a recent project.
  // 34 -> 35: 'browser-live' positions, shows and halts the agent browser view and keeps its settings secret in main.
  // 35 -> 41: the Mini Hub engine (editors, templates, create, cancel, open, folder picker).
  // 41 -> 42: workspace-trash (move a saved Unity project to the Trash; desktop only).
  // 42 -> 43: ui-language-set announces only the renderer's tr/en choice.
  // 43 -> 47: hub-install-catalog/plan/start/cancel install a Unity editor through the Unity CLI.
  // 47 -> 48: 'connectors' reaches the backend's /connectors routes (Settings > Bağlayıcılar) and keeps the UI secret in main.
  // 48 -> 49: 'team-link' sends the team link's setup and security calls from main with the UI secret.
  // 49 -> 51: the desktop sign-in panel starts and stops its dedicated PTY.
  // 51 -> 52: git-original, a file's text in the last commit for the change view.
  // 52 -> 53: the user's own words to a helper, sent with the UI secret the renderer never sees.
  // 53 -> 54: Continue is authenticated in the main process just like subagent-say.
  it('contains exactly 54 channels', () => {
    expect(ALLOWED_INVOKE_CHANNELS.size).toBe(54)
    expect(() => assertAllowedInvokeChannel('subagent-continue')).not.toThrow()
    expect(ALLOWED_INVOKE_CHANNELS.has('ui-language-set')).toBe(true)
    expect(() => assertAllowedInvokeChannel('ui-language-set')).not.toThrow()
    expect(ALLOWED_INVOKE_CHANNELS.has('computer-use')).toBe(true)
    expect(ALLOWED_INVOKE_CHANNELS.has('computer-use-live')).toBe(true)
  })

  it('allows welcome screen project information and Unity Hub actions', () => {
    for (const channel of ['workspace-info', 'open-unity-hub', 'authorize-workspace']) {
      expect(ALLOWED_INVOKE_CHANNELS.has(channel)).toBe(true)
      expect(() => assertAllowedInvokeChannel(channel)).not.toThrow()
    }
  })

  it('allows the editor install channels', () => {
    for (const channel of ['hub-install-catalog', 'hub-install-plan', 'hub-install-start', 'hub-install-cancel']) {
      expect(ALLOWED_INVOKE_CHANNELS.has(channel)).toBe(true)
      expect(() => assertAllowedInvokeChannel(channel)).not.toThrow()
    }
  })

  it('app-zoom-set is whitelisted', () => {
    expect(ALLOWED_INVOKE_CHANNELS.has('app-zoom-set')).toBe(true)
    expect(() => assertAllowedInvokeChannel('app-zoom-set')).not.toThrow()
  })

  it("remote-control kanalı whitelist'te", () => {
    expect(ALLOWED_INVOKE_CHANNELS.has('remote-control')).toBe(true)
    expect(ALLOWED_INVOKE_CHANNELS.has('team-link')).toBe(true)
  })

  it("notify kanalı whitelist'te", () => {
    expect(ALLOWED_INVOKE_CHANNELS.has('notify')).toBe(true)
  })

  it("approval-mode-set kanalı whitelist'te", () => {
    expect(ALLOWED_INVOKE_CHANNELS.has('approval-mode-set')).toBe(true)
  })

  it("read-image-file kanalı whitelist'te", () => {
    expect(ALLOWED_INVOKE_CHANNELS.has('read-image-file')).toBe(true)
  })

  it('read-model-file kanalı whitelist\'te', () => {
    expect(ALLOWED_INVOKE_CHANNELS.has('read-model-file')).toBe(true)
  })

  it('çalışma alanı yolu çeviri kanalları whitelist\'te', () => {
    expect(ALLOWED_INVOKE_CHANNELS.has('backend-workspace-path')).toBe(true)
    expect(ALLOWED_INVOKE_CHANNELS.has('host-workspace-path')).toBe(true)
  })

  it('git-status kanalı whitelist\'te', () => {
    expect(ALLOWED_INVOKE_CHANNELS.has('git-status')).toBe(true)
  })

  it('her kanal benzersiz', () => {
    const arr = [...ALLOWED_INVOKE_CHANNELS]
    expect(arr.length).toBe(new Set(arr).size)
  })

  it('dosya kanallarının hepsi whitelist\'te', () => {
    const expected = ['get-backend-base-url', 'open-file-dialog', 'open-folder-dialog', 'read-directory',
      'read-file', 'write-file', 'file-exists',
      'create-file', 'create-folder', 'rename-entry', 'delete-entry', 'move-entry',
      'delete-file']
    for (const ch of expected) {
      expect(ALLOWED_INVOKE_CHANNELS.has(ch)).toBe(true)
    }
  })

  it('app-token-get kanalı whitelist\'te', () => {
    expect(ALLOWED_INVOKE_CHANNELS.has('app-token-get')).toBe(true)
  })

  it('path-exists kanalı whitelist\'te', () => {
    expect(ALLOWED_INVOKE_CHANNELS.has('path-exists')).toBe(true)
  })

  it('open-video-dialog kanalı whitelist\'te', () => {
    expect(ALLOWED_INVOKE_CHANNELS.has('open-video-dialog')).toBe(true)
  })

  it('terminal kanalları whitelist\'te', () => {
    for (const ch of ['terminal-spawn', 'terminal-write', 'terminal-resize', 'cli-login-spawn', 'cli-login-kill']) {
      expect(ALLOWED_INVOKE_CHANNELS.has(ch)).toBe(true)
    }
  })
})
