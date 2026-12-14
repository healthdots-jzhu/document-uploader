// Writes web/.env.local from the deployed stack's outputs.
// Usage: npm run env:from-stack [-- <stack-name>]   (default: DocumentService)
// Uses the AWS CLI with your current credentials and region.
import { execFileSync } from 'node:child_process'
import { writeFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const stack = process.argv[2] ?? 'DocumentService'
if (!/^[A-Za-z][A-Za-z0-9-]{0,127}$/.test(stack)) {
  console.error(`Invalid stack name: ${stack}`)
  process.exit(1)
}

let raw
try {
  raw = execFileSync(
    'aws',
    ['cloudformation', 'describe-stacks', '--stack-name', stack, '--query', 'Stacks[0].Outputs', '--output', 'json'],
    { encoding: 'utf8', shell: process.platform === 'win32', stdio: ['ignore', 'pipe', 'inherit'] },
  )
} catch {
  console.error(`Could not read the outputs of stack "${stack}". Check your AWS credentials and region.`)
  process.exit(1)
}

const outputs = Object.fromEntries(JSON.parse(raw).map((o) => [o.OutputKey, o.OutputValue]))
const missing = ['TokenUrl', 'WebClientId', 'ControlApiUrl', 'UploadServiceUrl'].filter((k) => !outputs[k])
if (missing.length) {
  console.error(`Stack "${stack}" has no output(s): ${missing.join(', ')}`)
  process.exit(1)
}

const target = fileURLToPath(new URL('../.env.local', import.meta.url))
writeFileSync(target, [
  `# Generated from stack ${stack} by scripts/env-from-stack.mjs`,
  `VITE_COGNITO_DOMAIN=${outputs.TokenUrl.replace(/\/oauth2\/token$/, '')}`,
  `VITE_COGNITO_CLIENT_ID=${outputs.WebClientId}`,
  `CONTROL_API_URL=${outputs.ControlApiUrl}`,
  `UPLOAD_SERVICE_URL=${outputs.UploadServiceUrl}`,
  '',
].join('\n'))
console.log(`Wrote ${target}`)
