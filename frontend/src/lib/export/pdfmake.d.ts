// The parts of pdfmake's browser build (MIT) that Orbit uses. The build bundles its own pdfkit and fonts loader.

// fontkit (MIT, pdfkit's font reader): only the unit tests use it, to check the font coverage list.
declare module 'fontkit' {
  export function create(data: Uint8Array): { hasGlyphForCodePoint(cp: number): boolean }
}
declare module 'pdfmake/build/pdfmake.js' {
  interface PdfOutput {
    getBuffer(): Promise<Uint8Array>
    /** The PDFKit document after layout (lib/export/pdf-render.ts reaches its class through it once). */
    getStream(): Promise<object>
  }
  interface PdfMake {
    addVirtualFileSystem(vfs: Record<string, string>): void
    setFonts(fonts: Record<string, { normal: string; bold: string; italics: string; bolditalics: string }>): void
    setUrlAccessPolicy(policy: (url: string) => boolean): void
    setProgressCallback(cb: ((progress: number) => void) | undefined): void
    createPdf(definition: object, options?: object): PdfOutput
  }
  const pdfMake: PdfMake
  export default pdfMake
}
