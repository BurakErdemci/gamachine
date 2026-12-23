import { BaseWindow, powerMonitor, screen, View } from 'electron'
import type { Cell, FrameStrip } from './computer-frame'

/**
 * Whether `setContentProtection` leaves a window out of a picture of the screen, rather than black in it.
 * Electron 34.4 to 35.3 and 36.0 to 36.2.0 ask Windows for the black kind (electron#45990; measured on 34.5.8:
 * affinity 1, black lines in a screen picture). There the frame is better left as it is: the agent's own
 * pictures are of one window at a time and never hold it (measured: the same bytes with and without).
 */
export function capturesWithout(platform: string, electron = ''): boolean {
  if (platform !== 'win32') return true
  const [major, minor, patch] = electron.split('.').map(Number)
  return major > 36 || (major === 36 && (minor > 2 || (minor === 2 && patch >= 1))) || (major === 35 && minor >= 4)
}

/** One strip of the frame: no page, no focus, no taskbar button, and every click goes to what is under it. */
export function createFrameStrip(): FrameStrip {
  const mac = process.platform === 'darwin'
  const win = new BaseWindow({
    show: false, frame: false, transparent: true, hasShadow: false, thickFrame: false, roundedCorners: false,
    resizable: false, movable: false, minimizable: false, maximizable: false, fullscreenable: false,
    focusable: false, skipTaskbar: true, enableLargerThanScreen: true, title: 'Gamachine',
    // A tool window has no place in Alt+Tab; a panel does not activate the app.
    type: mac ? 'panel' : 'toolbar',
  })
  win.setIgnoreMouseEvents(true)
  if (capturesWithout(process.platform, process.versions.electron)) win.setContentProtection(true)
  const views: View[] = []
  let over: boolean | null = null
  return {
    place: rect => win.setBounds(rect),
    draw(cells: Cell[]) {
      cells.forEach((cell, i) => {
        if (!views[i]) { views[i] = new View(); win.contentView.addChildView(views[i]) }
        const { color, ...bounds } = cell
        views[i].setBackgroundColor(color)
        views[i].setBounds(bounds)
      })
      views.splice(cells.length).forEach(view => win.contentView.removeChildView(view))
    },
    opacity: value => win.setOpacity(value),
    show: () => win.showInactive(),
    hide: () => { if (!win.isDestroyed()) win.hide() },
    layer(above) {
      const top = above === null
      if (over !== top) {
        over = top
        win.setAlwaysOnTop(top, 'screen-saver')
        // Over the whole screen it follows the user from Space to Space; around a window it stays with the window.
        if (mac) win.setVisibleOnAllWorkspaces(top, { visibleOnFullScreen: top, skipTransformProcessType: true })
      }
      if (above === null) return true
      try { win.moveAbove(`window:${above}:0`); return true } catch { return false }
    },
    close: () => { if (!win.isDestroyed()) win.destroy() },
  }
}

/** Tells the live view when the screens it measured are no longer the ones the user has. */
export function watchScreens(live: { screensChanged(): void; screenLocked(locked: boolean): void }) {
  const changed = () => live.screensChanged()
  screen.on('display-added', changed)
  screen.on('display-removed', changed)
  screen.on('display-metrics-changed', changed)
  powerMonitor.on('lock-screen', () => live.screenLocked(true))
  powerMonitor.on('unlock-screen', () => live.screenLocked(false))
}
