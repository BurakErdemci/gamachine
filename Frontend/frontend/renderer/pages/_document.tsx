import { Html, Head, Main, NextScript } from 'next/document'

// The default theme is on <html> in the served markup, so the first frame already paints Arena
// instead of the grey base tokens. A stored theme replaces it on mount (lib/appearance.ts); an
// inline script could apply it earlier, but the CSP forbids inline scripts.
export default function Document() {
  return (
    <Html lang="en" data-theme="arena">
      {process.env.REMOTE_WEB === '1' ? (
        <Head>
          <link rel="manifest" href="/manifest.webmanifest" />
          <link rel="apple-touch-icon" href="/apple-touch-icon.png" />
          <meta name="theme-color" content="#0D1018" />
          <meta name="apple-mobile-web-app-capable" content="yes" />
          <meta name="mobile-web-app-capable" content="yes" />
          <meta name="apple-mobile-web-app-title" content="Gamachine" />
          <meta name="apple-mobile-web-app-status-bar-style" content="black" />
        </Head>
      ) : <Head />}
      <body>
        <Main />
        <NextScript />
      </body>
    </Html>
  )
}
