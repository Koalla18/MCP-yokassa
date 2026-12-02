import {Activity as Pulse, ArrowRight, ArrowUpRight, CircleCheck, CircleDollarSign, ClipboardCheck, Eye, Flag, Layers3, ShieldCheck} from 'lucide-react';
import {filterCases,money,timestamp,type Case,type Workspace,type Filter} from './model';
import {ActivityList} from './presentation';
import {CaseTable} from './queue';
export function Overview({data,select,queue,open}:{data:Workspace;select:(c:Case)=>void;queue:(f:Filter)=>void;open:(v:'actions'|'activity'|'integrations'|'obligations')=>void}) {
  const {metrics:m,cases,actions}=data, unit=m.currency;
  const orderedActivity=[...data.activity].sort((a,b)=>b.at.localeCompare(a.at));
  const lastScan=orderedActivity.find(a=>a.kind.toLowerCase().includes('scan'));
  const cells=[
    {title:'К согласованию',type:'collect',icon:ClipboardCheck},
    {title:'Ручная проверка',type:'review',icon:Flag},
    {title:'Наблюдение',type:'observe',icon:Eye},
    {title:'Сверено',type:'clear',icon:CircleCheck}
  ] as const;
  const work=filterCases(cases.filter(c=>c.disposition!=='clear'),'','all','','priority');
  return <div className="stack">
    <section className="summary-grid" aria-label="Финансовые показатели">
      <button className="feature-metric" onClick={()=>queue('all')}><span><Layers3 size={16}/> Обязательства под вниманием</span><strong>{money(m.exposure_minor,unit)}</strong><small>Сумма обязательств с отклонениями <ArrowUpRight size={15}/></small></button>
      <button className="metric" onClick={()=>queue('collect')}><span><CircleDollarSign size={16}/> К восстановлению</span><strong>{money(m.recoverable_minor,unit)}</strong><small>Допустимо предложить к оплате <ArrowUpRight size={14}/></small></button>
      <button className="metric" onClick={()=>open('actions')}><span><ShieldCheck size={16}/> Оплачено после действий</span><strong>{money(m.recovered_minor,unit)}</strong><small>Независимо подтверждённые оплаты <ArrowUpRight size={14}/></small></button>
    </section>
    <section className="panel decision-strip"><div className="strip-title"><Pulse size={17}/><b>Результаты сверки</b><small>{cases.length} решений</small></div><div className="strip-items">
      {cells.map(({title,type,icon:Icon})=><button onClick={()=>queue(type)} key={type}><i className={'square '+type}><Icon size={16}/></i><span>{title}</span><b>{cases.filter(c=>c.disposition===type).length}</b></button>)}</div></section>
    <div className="overview-body">
      <section className="panel"><div className="panel-head"><div><h2>Очередь дел</h2><small>Открытые дела по приоритету</small></div><button className="text-btn" onClick={()=>queue('all')}>Все дела <ArrowRight size={14}/></button></div>
      <CaseTable compact items={work.slice(0,6)} select={select}/></section>
      <section className="panel"><div className="panel-head"><h2>Журнал агента</h2><button className="icon-btn" onClick={()=>open('activity')} aria-label="Открыть журнал"><ArrowUpRight size={17}/></button></div><ActivityList compact rows={orderedActivity.slice(0,4)}/></section>
    </div>
    <section className="panel operational"><div><small>Последняя сверка</small><b>{timestamp(lastScan?.at)}</b></div><button onClick={()=>open('obligations')}><small>Этапов в реестре</small><b>{data.obligations.length}</b></button><button onClick={()=>open('actions')}><small>Согласовано к исполнению</small><b>{actions.filter(a=>a.status==='approved').length}</b></button><button onClick={()=>open('integrations')}><small>Источники и подключения</small><b>{data.integrations.length} <ArrowUpRight size={15}/></b></button></section>
  </div>;
}

