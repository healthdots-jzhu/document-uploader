/** Generated test files that exercise the validation layers, each with the outcome to expect
 * under the default policy (config/document-types.json). */

/** Smallest well-formed one-page PDF; `extraCatalog` is spliced into the document catalog. */
function buildPdf(extraCatalog = ''): Uint8Array<ArrayBuffer> {
  const content = 'BT /F1 24 Tf 72 720 Td (docsvc test document) Tj ET'
  const objects = [
    `<< /Type /Catalog /Pages 2 0 R ${extraCatalog}>>`,
    '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>',
    `<< /Length ${content.length} >>\nstream\n${content}\nendstream`,
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
  ]
  // ASCII only, so string offsets equal byte offsets in the xref table.
  let pdf = '%PDF-1.4\n'
  const offsets: number[] = []
  objects.forEach((body, i) => {
    offsets.push(pdf.length)
    pdf += `${i + 1} 0 obj\n${body}\nendobj\n`
  })
  const xref = pdf.length
  pdf += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`
  offsets.forEach((offset) => (pdf += `${String(offset).padStart(10, '0')} 00000 n \n`))
  pdf += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`
  return new TextEncoder().encode(pdf)
}

const PNG_1X1 =
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=='

const text = (value: string) => new TextEncoder().encode(value)

export interface Sample {
  label: string
  expect: string
  make: () => File
}

export const SAMPLES: Sample[] = [
  {
    label: 'Valid PDF',
    expect: 'STORED',
    make: () => new File([buildPdf()], 'sample.pdf', { type: 'application/pdf' }),
  },
  {
    label: 'PNG image',
    expect: 'STORED',
    make: () => new File([Uint8Array.from(atob(PNG_1X1), (c) => c.charCodeAt(0))], 'pixel.png', { type: 'image/png' }),
  },
  {
    label: 'PDF with JavaScript',
    expect: 'REJECTED · ACTIVE_CONTENT_NOT_ALLOWED',
    make: () => new File([buildPdf('/OpenAction << /S /JavaScript /JS (void 0) >> ')], 'active-content.pdf',
                         { type: 'application/pdf' }),
  },
  {
    label: 'Text named .pdf',
    expect: 'REJECTED · CONTENT_MISMATCH',
    make: () => new File([text('This is plain text, not a PDF.\n')], 'not-a-pdf.pdf', { type: 'application/pdf' }),
  },
  {
    label: 'Double extension',
    expect: 'REJECTED · TYPE_NOT_ALLOWED',
    make: () => new File([buildPdf()], 'invoice.exe.pdf', { type: 'application/pdf' }),
  },
  {
    label: 'Unsupported .txt',
    expect: 'REJECTED · TYPE_NOT_ALLOWED',
    make: () => new File([text('plain text\n')], 'notes.txt', { type: 'text/plain' }),
  },
]

/** Expected outcome of files created from a sample (shown next to the file name). */
export const expectations = new WeakMap<File, string>()

export function makeSample(sample: Sample): File {
  const file = sample.make()
  expectations.set(file, sample.expect)
  return file
}
