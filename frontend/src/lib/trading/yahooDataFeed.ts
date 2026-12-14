import {
  type BarsRequest,
  istStringToUtcSeconds,
  OpenAlgoDataFeed,
  utcSecondsToIstDateString,
} from 'openalgo-charts'

/** Yahoo's rolling retention must also survive the REST adapter's IST date rounding. */
export class YahooDataFeed extends OpenAlgoDataFeed {
  override getBars(request: BarsRequest) {
    const days =
      request.interval === '1m'
        ? 7
        : request.interval.endsWith('m')
          ? 60
          : request.interval === '1h'
            ? 730
            : null
    if (days === null) return super.getBars(request)
    const date = utcSecondsToIstDateString(Date.now() / 1000 - (days - 1) * 86400)
    const earliest = istStringToUtcSeconds(`${date} 00:00:00`)
    if (request.to !== undefined && request.to < earliest) return Promise.resolve([])
    return super.getBars({ ...request, from: Math.max(request.from ?? earliest, earliest) })
  }
}
