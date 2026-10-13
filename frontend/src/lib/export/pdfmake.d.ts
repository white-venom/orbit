// The parts of pdfmake's browser build (MIT) that Orbit uses. The build bundles its own pdfkit and fonts loader.
declare module 'pdfmake/build/pdfmake.js' {
  interface PdfOutput {
    getBuffer(): Promise<Uint8Array>
  }
  interface PdfMake {
    addVirtualFileSystem(vfs: Record<string, string>): void
    setProgressCallback(cb: ((progress: number) => void) | undefined): void
    createPdf(definition: object, options?: object): PdfOutput
  }
  const pdfMake: PdfMake
  export default pdfMake
}

// Roboto (Apache-2.0) as base64, from pdfmake's own package: embedded in every PDF, nothing is fetched.
declare module 'pdfmake/build/vfs_fonts.js' {
  const vfs: Record<string, string>
  export default vfs
}
