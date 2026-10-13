// The fonts embedded in every export PDF, from the app's own packages (no CDN): Roboto (Apache-2.0, pdfmake's copy;
// regular, medium for bold, italic for notes) and Noto Sans Devanagari (OFL-1.1, Fontsource's Devanagari subset) for
// Hindi. Bundled into the PDF worker only (about 0.8 MB as text), so pages never load them.
// Noto's WOFF files only: fontkit 2.0.4 (inside pdfmake) can't read Fontsource's 500 WOFF, and its WOFF2 subsets lose
// their outlines. 600 (semi-bold) is the bold; export-quality.test.ts checks both faces print and keep their glyphs.
import robotoRegular from 'pdfmake/build/fonts/Roboto/Roboto-Regular.ttf?inline'
import robotoMedium from 'pdfmake/build/fonts/Roboto/Roboto-Medium.ttf?inline'
import robotoItalic from 'pdfmake/build/fonts/Roboto/Roboto-Italic.ttf?inline'
import notoRegular from '@fontsource/noto-sans-devanagari/files/noto-sans-devanagari-devanagari-400-normal.woff?inline'
import notoBold from '@fontsource/noto-sans-devanagari/files/noto-sans-devanagari-devanagari-600-normal.woff?inline'
import { NOTO_DEVANAGARI } from './pdf-definition'

/** "data:font/ttf;base64,AAEA…" → the base64 part pdfmake's virtual file system takes. */
const base64 = (dataUrl: string) => dataUrl.slice(dataUrl.indexOf(',') + 1)

export const PDF_VFS: Record<string, string> = {
  'Roboto-Regular.ttf': base64(robotoRegular),
  'Roboto-Medium.ttf': base64(robotoMedium),
  'Roboto-Italic.ttf': base64(robotoItalic),
  'NotoSansDevanagari-Regular.woff': base64(notoRegular),
  'NotoSansDevanagari-SemiBold.woff': base64(notoBold),
}

export const PDF_FONTS = {
  // Bold italic is never used: it falls back to medium.
  Roboto: { normal: 'Roboto-Regular.ttf', bold: 'Roboto-Medium.ttf', italics: 'Roboto-Italic.ttf', bolditalics: 'Roboto-Medium.ttf' },
  [NOTO_DEVANAGARI]: {
    normal: 'NotoSansDevanagari-Regular.woff',
    bold: 'NotoSansDevanagari-SemiBold.woff',
    italics: 'NotoSansDevanagari-Regular.woff',
    bolditalics: 'NotoSansDevanagari-SemiBold.woff',
  },
}
