/** Shapes of the backend's JSON responses (see src/docsvc_common/models.py: to_public). */

export type Status =
  | 'PENDING_UPLOAD'
  | 'UPLOADED'
  | 'VALIDATING'
  | 'SCANNING'
  | 'STORED'
  | 'REJECTED'
  | 'INFECTED'
  | 'SCAN_FAILED'
  | 'FAILED'

export const TERMINAL: ReadonlySet<string> = new Set(['STORED', 'REJECTED', 'INFECTED', 'SCAN_FAILED', 'FAILED'])

export interface ErrorBody {
  code: string
  message: string
}

export interface DocumentView {
  documentId: string
  batchId: string
  fileName: string
  status: Status
  typeId?: string
  sizeBytes?: number
  sha256?: string
  clientReference?: string
  createdAt: string
  updatedAt: string
  error?: ErrorBody
  scan?: { verdict?: string; scannedAt?: string }
  links: { self: string; content?: string }
}

export interface BatchView {
  batchId: string
  complete: boolean
  counts: Record<string, number>
  documents: DocumentView[]
}

/** POST /v1/documents on the Upload Service. */
export interface UploadResponse {
  batchId: string
  documents: DocumentView[]
  links: { batch: string }
}

export interface PresignedUpload {
  method: 'POST'
  url: string
  fields: Record<string, string>
  expiresAt: string
}

/** One entry of POST /v1/uploads: rejected files carry only index, fileName, status and error. */
export type InitiatedDocument = Partial<DocumentView> & {
  index: number
  fileName: string
  status: Status
  error?: ErrorBody
  upload?: PresignedUpload
}

export interface InitiateResponse {
  batchId: string
  documents: InitiatedDocument[]
  links: { batch: string }
}

export interface DocumentTypes {
  maxFilesPerRequest: number
  maxRequestSizeBytes: number
  types: { typeId: string; extensions: string[]; mimeTypes: string[]; maxSizeBytes: number }[]
}
