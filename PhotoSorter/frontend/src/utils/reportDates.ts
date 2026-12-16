// Keep folder date detection aligned with archive_layout.report_identity.
export function folderReportDate(relative:string):string|null {
  const folders=relative.split('/').slice(0,-1).reverse()
  for(const folder of folders){
    const matches=folder.matchAll(/(?<!\d)(?:(\d{4})[-._](\d{1,2})[-._](\d{1,2})|(\d{1,2})[-._](\d{1,2})[-._](\d{4}))(?!\d)/g)
    for(const match of matches){
      const [,y,m,d,day,month,year]=match
      const yy=Number(y||year),mm=Number(m||month),dd=Number(d||day)
      if(yy<1||yy>9999||mm<1||mm>12||dd<1||dd>31)continue
      const leap=yy%4===0&&(yy%100!==0||yy%400===0)
      const days=[31,leap?29:28,31,30,31,30,31,31,30,31,30,31]
      if(dd>days[mm-1]!)continue
      return String(yy).padStart(4,'0')+'-'+String(mm).padStart(2,'0')+'-'+String(dd).padStart(2,'0')
    }
  }
  return null
}
