import {describe,expect,it} from 'vitest'
import {folderReportDate} from '../src/utils/reportDates'

describe('folder report dates',()=>{
  it('finds dates in nested report folders rather than filenames',()=>{
    expect(folderReportDate('Декабрь/01.12.2026 Иван/extra/IMG.jpg')).toBe('2026-12-01')
    expect(folderReportDate('Декабрь/2026-12-09/CLIP.mp4')).toBe('2026-12-09')
    expect(folderReportDate('2026-12-01.jpg')).toBeNull()
  })
  it('validates calendar dates and chooses the nearest valid folder',()=>{
    expect(folderReportDate('01.12.2026/2026-12-09/IMG.jpg')).toBe('2026-12-09')
    expect(folderReportDate('01.12.2026/31.02.2026/IMG.jpg')).toBe('2026-12-01')
    expect(folderReportDate('29.02.2024/IMG.jpg')).toBe('2024-02-29')
    expect(folderReportDate('29.02.2026/IMG.jpg')).toBeNull()
  })
})
