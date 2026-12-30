// Use factorio_mcp's own SDK installation, server and authenticated RCON transport.
import { createRequire } from 'node:module'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
import assert from 'node:assert/strict'
import { setTimeout as sleep } from 'node:timers/promises'

const root = process.argv[2]
const require = createRequire(join(root, 'package.json'))
const { Client } = require('@modelcontextprotocol/sdk/client/index.js')
const { InMemoryTransport } = require('@modelcontextprotocol/sdk/inMemory.js')
const { z } = require('zod')
const load = file => import(pathToFileURL(join(root, file)).href)
const { createServer } = await load('src/server.mjs')
const { connection, versions, uc } = JSON.parse(readFileSync(0, 'utf8'))
const providers = [{channel: 'ydev-probe', tools: [{
  name: 'ydev_status', op: 'status', level: 'read',
  description: 'Check active mods and simulation tick', inputSchema: z.strictObject({})
}]}]
if (uc) providers.push((await load('providers/uc.mjs')).default)

const server = createServer({mode: 'read', providers, connection})
const client = new Client({name:'ydev', version:'1.0.0'})
const [a,b] = InMemoryTransport.createLinkedPair()
async function call(name) {
  const reply = await client.callTool({name, arguments:{}})
  if (reply.isError) throw Error(reply.content[0].text)
  return reply.structuredContent
}
try {
  await server.connect(a)
  await client.connect(b)
  const first = await call('ydev_status')
  for (const [mod, version] of Object.entries(versions)) {
    assert.equal(first.result.mods[mod], version, mod)
  }
  if (uc) {
    const info = (await call('uc_info')).result
    assert.equal(info.version, versions['ultimate-combinator'])
    assert.equal(info.protocol, 1)
    console.log('uc_info', info.version, info.mode)
  }
  await sleep(600)
  const last = await call('ydev_status')
  assert(last.tick > first.tick, 'simulation is not advancing')
  console.log('MCP/RCON', first.result.surface, first.tick, '->', last.tick)
} finally {
  await client.close()
  await server.close()
}
