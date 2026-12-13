// From frontend, run with Node 22.18+ before and after changing dateFormat.ts.
import { formatDateTime, formatDateTimeCompact, formatDate, formatTime }
  from './dateFormat.ts'

const rows = Array.from({ length: 1000 }, (_, i) => new Date(1700000000000 + i * 60000))
for (const format of [formatDateTime, formatDateTimeCompact, formatDate, formatTime]) {
  const samples = []
  let chars = 0
  for (let run = 0; run < 8; run++) {
    const start = performance.now()
    chars = 0
    for (const date of rows) chars += format(date).length
    if (run) samples.push(performance.now() - start)
  }
  samples.sort((a, b) => a - b)
  console.log(format.name, samples[3].toFixed(2), 'ms / 1000 rows', chars, 'chars')
}
