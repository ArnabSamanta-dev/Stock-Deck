import { useEffect, useMemo, useState } from 'react'
import { Languages, Loader2, MessageSquareText, Volume2, VolumeX } from 'lucide-react'

const HI_DIRECTION_MAP = {
  outperform: 'सकारात्मक झुकाव (निफ्टी 50 से बेहतर की संभावना)',
  underperform: 'नकारात्मक झुकाव (निफ्टी 50 से कमजोर रहने की संभावना)',
  neutral: 'कोई स्पष्ट बढ़त नहीं (तटस्थ)',
}

const SECTOR_CONTEXT = {
  'HDFCBANK.NS': {
    en: 'As a major private-sector bank, its near-term outlook is closely tied to RBI policy rates, deposit growth, and credit quality.',
    hi: 'एक प्रमुख निजी बैंक के रूप में, इसका प्रदर्शन RBI ब्याज दरों, जमा वृद्धि और लोन गुणवत्ता से जुड़ा है।',
  },
  'RELIANCE.NS': {
    en: 'Across its refining, telecom (Jio), and retail businesses, earnings momentum and capex/margin trends drive relative performance.',
    hi: 'रिफाइनिंग, टेलीकॉम (Jio) और रिटेल कारोबार में मार्जिन और कमाई के रुझान इसके प्रदर्शन को तय करते हैं।',
  },
  'TCS.NS': {
    en: 'As a large-cap IT exporter, global client tech spending and currency/treasury yields play a central role alongside domestic rates.',
    hi: 'एक बड़ी IT निर्यातक कंपनी के रूप में, वैश्विक क्लाइंट खर्च और मुद्रा/ट्रेजरी यील्ड इसके लिए महत्वपूर्ण हैं।',
  },
  'SUNPHARMA.NS': {
    en: 'In specialty and domestic pharmaceuticals, defensive healthcare demand and US/India product mix shape its risk profile.',
    hi: 'फार्मा क्षेत्र में, रक्षात्मक स्वास्थ्य मांग और स्पेशलिटी दवाओं की बिक्री इसके जोखिम-रिटर्न को आकार देती है।',
  },
}

function stripInlineCitations(text) {
  if (!text) return ''
  return text.replace(/\s*\[[a-zA-Z0-9_.:^,\s-]+\]/g, '').replace(/\s{2,}/g, ' ').trim()
}

function buildOpeningFraming(report, lang) {
  const { ticker, benchmark, horizon_weeks, forecast } = report
  const probPct = (forecast.final_probability * 100).toFixed(1)
  const price = forecast.ticker_price_at_issue
  const pricePhraseEn = price != null ? ` (latest close ₹${price.toLocaleString('en-IN')})` : ''
  const pricePhraseHi = price != null ? ` (नवीनतम भाव ₹${price.toLocaleString('en-IN')})` : ''
  const secCtx = SECTOR_CONTEXT[ticker]

  if (lang === 'hi') {
    const dirText = HI_DIRECTION_MAP[forecast.direction] || forecast.direction_label
    const secLine = secCtx ? secCtx.hi : ''
    if (forecast.direction === 'outperform') {
      return {
        lead: `अगले ${horizon_weeks} हफ्तों में ${ticker}${pricePhraseHi} में ${benchmark} (निफ्टी 50) से बेहतर प्रदर्शन करने की ${probPct}% संभावना दिख रही है। ${secLine}`,
        tone: `तेजी का संतुलित संकेत: ${dirText}।`,
        plain: `अगले ${horizon_weeks} हफ्तों में ${ticker} में ${benchmark} से बेहतर प्रदर्शन करने की ${probPct}% संभावना दिख रही है। ${secLine} ${dirText}।`,
      }
    }
    if (forecast.direction === 'underperform') {
      return {
        lead: `अगले ${horizon_weeks} हफ्तों में ${ticker}${pricePhraseHi} के ${benchmark} (निफ्टी 50) से आगे रहने की संभावना केवल ${probPct}% आंकी गई है। ${secLine}`,
        tone: `सतर्कता का संकेत: ${dirText}।`,
        plain: `अगले ${horizon_weeks} हफ्तों में ${ticker} के ${benchmark} से आगे रहने की संभावना केवल ${probPct}% आंकी गई है। ${secLine} ${dirText}।`,
      }
    }
    return {
      lead: `अगले ${horizon_weeks} हफ्तों के लिए ${ticker}${pricePhraseHi} बनाम ${benchmark} (निफ्टी 50) का अनुमान ${probPct}% पर संतुलित है। ${secLine}`,
      tone: `तटस्थ स्थिति: ${dirText}।`,
      plain: `अगले ${horizon_weeks} हफ्तों के लिए ${ticker} बनाम ${benchmark} का अनुमान ${probPct}% पर संतुलित है। ${secLine} ${dirText}।`,
    }
  }

  const secLine = secCtx ? secCtx.en : ''
  if (forecast.direction === 'outperform') {
    return {
      lead: `Over the next ${horizon_weeks} weeks, ${ticker}${pricePhraseEn} shows a constructive ${probPct}% probability of outperforming ${benchmark} (Nifty 50). ${secLine}`,
      tone: `Signal: ${forecast.direction_label}.`,
      plain: `Over the next ${horizon_weeks} weeks, ${ticker} shows a constructive ${probPct}% probability of outperforming ${benchmark}. ${secLine} Signal: ${forecast.direction_label}.`,
    }
  }
  if (forecast.direction === 'underperform') {
    return {
      lead: `Over the next ${horizon_weeks} weeks, ${ticker}${pricePhraseEn} carries a cautious ${probPct}% probability of beating ${benchmark} (Nifty 50), pointing to relative headwinds. ${secLine}`,
      tone: `Signal: ${forecast.direction_label}.`,
      plain: `Over the next ${horizon_weeks} weeks, ${ticker} carries a cautious ${probPct}% probability of beating ${benchmark}. ${secLine} Signal: ${forecast.direction_label}.`,
    }
  }
  return {
    lead: `Over the next ${horizon_weeks} weeks, ${ticker}${pricePhraseEn} sits in a balanced range vs ${benchmark} (Nifty 50) with a ${probPct}% probability of outperforming. ${secLine}`,
    tone: `Signal: ${forecast.direction_label}.`,
    plain: `Over the next ${horizon_weeks} weeks, ${ticker} sits in a balanced range vs ${benchmark} with a ${probPct}% probability of outperforming. ${secLine} Signal: ${forecast.direction_label}.`,
  }
}

function buildExplanation(report, lang) {
  if (!report) return null
  const { ticker, horizon_weeks, forecast, verdict, evidence_gaps, risk_and_portfolio, degraded_mode, from_cache } = report
  const shrink = forecast.components?.evidence_shrink_factor ?? 1.0
  const rawDrivers = verdict?.key_drivers || []
  const cleanDrivers = rawDrivers.map((d) => stripInlineCitations(d.driver)).filter(Boolean)
  const framing = buildOpeningFraming(report, lang)

  if (lang === 'hi') {
    const whyIntro =
      cleanDrivers.length > 0
        ? `${ticker} के लिए मुख्य प्रमाणित बिंदु (${cleanDrivers.length}):`
        : `विश्लेषण का सार: ${stripInlineCitations(verdict?.rationale) || 'डेटा सीमित है।'}`
    const sourceNote = 'प्रमाणित RBI और NSE रिकॉर्ड पर आधारित — पूरे दस्तावेज़ संदर्भ नीचे देखें।'
    const gapSummary =
      shrink < 1.0
        ? `आधिकारिक तिमाही नतीजों की कमी के कारण विश्वास स्तर को 50% की ओर ${shrink}x गुणक से कम किया गया है। कुल ${evidence_gaps?.length || 0} डेटा सीमाएँ दर्ज हैं, और ऐतिहासिक बैकटेस्ट में नियम-आधारित मॉडल ने 50% से अधिक कोई सिद्ध बढ़त नहीं दिखाई है।`
        : `कुल ${evidence_gaps?.length || 0} डेटा सीमाएँ दर्ज हैं (जैसे अनएडजस्टेड कीमतें और केवल दैनिक डेटा)। ऐतिहासिक बैकटेस्ट में नियम-आधारित हिस्से ने 50% से अधिक कोई सिद्ध बढ़त नहीं दिखाई है।`
    const riskSummary = risk_and_portfolio
      ? `पेपर पोर्टफोलियो में ${ticker} के लिए प्रस्तावित हिस्सा ${risk_and_portfolio.proposed_target_weight_pct}% है (सेक्टर कुल: ${risk_and_portfolio.sector_exposure_after_pct}%, जोखिम सीमा के भीतर: ${risk_and_portfolio.within_limits ? 'हाँ' : 'नहीं'})। कोई ऑटो-ट्रेड नहीं किया गया है।`
      : null
    const degradedNote = degraded_mode?.active
      ? 'ध्यान दें: भाषा मॉडल अनुपलब्ध होने के कारण यह केवल नियम-आधारित विश्लेषण है।'
      : null
    const disclaimer =
      'महत्वपूर्ण सूचना: यह केवल शैक्षिक शोध और पेपर ट्रेडिंग (आभासी पूंजी) के लिए है। यह SEBI-पंजीकृत निवेश सलाह नहीं है और किसी भी रिटर्न की कोई गारंटी नहीं है।'

    const speechText = [framing.plain, degradedNote, whyIntro, ...cleanDrivers.slice(0, 2), sourceNote, gapSummary, riskSummary, disclaimer]
      .filter(Boolean)
      .join(' ')

    return {
      heading: 'सारांश',
      badge: `${ticker} · ${horizon_weeks}W · ${from_cache ? 'कैश्ड रिपोर्ट' : 'नया विश्लेषण'}`,
      framing,
      whyIntro,
      drivers: cleanDrivers,
      sourceNote,
      gapSummary,
      riskSummary,
      degradedNote,
      disclaimer,
      speechText,
    }
  }

  const whyIntro =
    cleanDrivers.length > 0
      ? `Key verified takeaways for ${ticker} (${cleanDrivers.length}):`
      : `Summary rationale: ${stripInlineCitations(verdict?.rationale) || 'Limited data available.'}`
  const sourceNote = 'Backed by verified RBI & NSE records — full passage citations below.'
  const gapSummary =
    shrink < 1.0
      ? `Because official company results were incomplete for ${ticker}, confidence was shrunk toward 50% by ${shrink}x. ${evidence_gaps?.length || 0} data limitation(s) are noted, and historical backtests show the rule-based component has no proven edge over a 50% baseline.`
      : `${evidence_gaps?.length || 0} data limitation(s) are noted (such as unadjusted daily closes and no intraday data), and historical backtests show the rule-based component has no proven edge over a 50% baseline.`
  const riskSummary = risk_and_portfolio
    ? `Suggested paper-portfolio target weight for ${ticker}: ${risk_and_portfolio.proposed_target_weight_pct}% (sector total: ${risk_and_portfolio.sector_exposure_after_pct}%, within risk limits: ${risk_and_portfolio.within_limits ? 'Yes' : 'No'}). No real or automatic trades are ever placed.`
    : null
  const degradedNote = degraded_mode?.active
    ? `Note: Language model was unavailable, so this shows rule-based analysis only.`
    : null
  const disclaimer =
    'Important: Paper trading and educational research only. This is NOT SEBI-registered investment advice, and there are no guaranteed returns.'

  const speechText = [framing.plain, degradedNote, whyIntro, ...cleanDrivers.slice(0, 2), sourceNote, gapSummary, riskSummary, disclaimer]
    .filter(Boolean)
    .join(' ')

  return {
    heading: 'Summary',
    badge: `${ticker} · ${horizon_weeks}W · ${from_cache ? 'Cached report' : 'Fresh analysis'}`,
    framing,
    whyIntro,
    drivers: cleanDrivers,
    sourceNote,
    gapSummary,
    riskSummary,
    degradedNote,
    disclaimer,
    speechText,
  }
}

export function PlainLanguageExplainer({ report, lang, setLang, loading, activeTicker }) {
  const [isSpeaking, setIsSpeaking] = useState(false)
  const speechSupported =
    typeof window !== 'undefined' &&
    'speechSynthesis' in window &&
    typeof window.SpeechSynthesisUtterance !== 'undefined'

  const content = useMemo(() => buildExplanation(report, lang), [report, lang])

  const stopSpeech = () => {
    if (speechSupported) {
      window.speechSynthesis.cancel()
    }
    setIsSpeaking(false)
  }

  useEffect(() => {
    stopSpeech()
    return () => {
      if (speechSupported) window.speechSynthesis.cancel()
    }
  }, [report?.run_id, lang])

  const handleToggleSpeech = () => {
    if (!speechSupported || !content) return
    if (isSpeaking) {
      stopSpeech()
      return
    }
    window.speechSynthesis.cancel()
    const utter = new window.SpeechSynthesisUtterance(content.speechText)
    const targetLang = lang === 'hi' ? 'hi-IN' : 'en-IN'
    utter.lang = targetLang
    const voices = window.speechSynthesis.getVoices ? window.speechSynthesis.getVoices() : []
    const preferred =
      voices.find((v) => v.lang?.toLowerCase() === targetLang.toLowerCase()) ||
      voices.find((v) => v.lang?.toLowerCase().startsWith(lang === 'hi' ? 'hi' : 'en'))
    if (preferred) utter.voice = preferred
    utter.onend = () => setIsSpeaking(false)
    utter.onerror = () => setIsSpeaking(false)
    setIsSpeaking(true)
    window.speechSynthesis.speak(utter)
  }

  if (!content) {
    if (!loading) return null
    return (
      <section className="w-full rounded-2xl border border-emerald-200 bg-emerald-50/50 p-6 shadow-xs sm:p-7">
        <div className="flex items-center gap-2.5 text-base font-semibold text-slate-800">
          <Loader2 className="h-5 w-5 animate-spin text-indigo-600" />
          <span>
            {lang === 'hi'
              ? `${activeTicker} के लिए सारांश तैयार हो रहा है...`
              : `Preparing summary for ${activeTicker}...`}
          </span>
        </div>
      </section>
    )
  }

  return (
    <section className="w-full min-w-0 rounded-2xl border border-emerald-200 bg-emerald-50/50 p-6 shadow-xs sm:p-7">
      <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 flex-wrap items-center gap-3">
          <h2 className="flex items-center gap-2 text-lg font-bold text-slate-900">
            <MessageSquareText className="h-5 w-5 shrink-0 text-emerald-600" />
            <span>{content.heading}</span>
          </h2>
          <span className="rounded-full border border-emerald-300 bg-white px-3 py-0.5 text-xs font-semibold text-emerald-800">
            {content.badge}
          </span>
          {loading && activeTicker && (
            <span className="inline-flex items-center gap-1.5 text-xs font-medium text-indigo-700">
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              {lang === 'hi' ? `${activeTicker} अपडेट हो रहा है...` : `Updating for ${activeTicker}...`}
            </span>
          )}
        </div>

        <div className="flex shrink-0 flex-wrap items-center gap-2.5">
          <div className="inline-flex rounded-lg border border-emerald-200 bg-white p-0.5 text-xs shadow-2xs" role="group" aria-label="Summary language">
            <button
              type="button"
              aria-pressed={lang === 'en'}
              onClick={() => setLang('en')}
              className={`inline-flex items-center gap-1 rounded-md px-3 py-1.5 font-semibold transition focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 ${
                lang === 'en' ? 'bg-indigo-600 text-white' : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              <Languages className="h-3.5 w-3.5" aria-hidden="true" /> EN
            </button>
            <button
              type="button"
              aria-pressed={lang === 'hi'}
              onClick={() => setLang('hi')}
              className={`rounded-md px-3 py-1.5 font-semibold transition focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 ${
                lang === 'hi' ? 'bg-indigo-600 text-white' : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              हिंदी
            </button>
          </div>

          {speechSupported ? (
            <button
              type="button"
              aria-pressed={isSpeaking}
              onClick={handleToggleSpeech}
              className={`inline-flex items-center gap-1.5 rounded-lg border px-3.5 py-2 text-xs font-semibold transition focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo-600 ${
                isSpeaking
                  ? 'border-rose-300 bg-rose-50 text-rose-700 hover:bg-rose-100'
                  : 'border-emerald-300 bg-white text-emerald-800 hover:bg-emerald-100/60'
              }`}
            >
              {isSpeaking ? <VolumeX className="h-4 w-4" aria-hidden="true" /> : <Volume2 className="h-4 w-4" aria-hidden="true" />}
              {isSpeaking ? (lang === 'hi' ? 'रोकें' : 'Stop') : lang === 'hi' ? 'सुनें' : 'Listen'}
            </button>
          ) : (
            <span className="text-xs text-slate-500">
              {lang === 'hi' ? 'वॉइस रीडआउट इस ब्राउज़र में उपलब्ध नहीं है' : 'Voice readout unavailable in this browser'}
            </span>
          )}
        </div>
      </div>

      <div className="min-w-0 space-y-4 break-words text-base leading-relaxed text-slate-700">
        <p className="text-slate-800">
          <span className="font-medium text-slate-900">{content.framing.lead}</span>{' '}
          <span className="font-semibold text-emerald-800 underline decoration-emerald-400/70 decoration-2 underline-offset-4">
            {content.framing.tone}
          </span>
        </p>

        {content.degradedNote && (
          <p className="border-l-2 border-amber-500 pl-3.5 text-sm font-medium text-amber-800">
            {content.degradedNote}
          </p>
        )}

        <div>
          <p className="text-sm font-semibold text-slate-800">{content.whyIntro}</p>
          {content.drivers.length > 0 && (
            <ul className="mt-2 space-y-2 pl-5 text-sm leading-relaxed text-slate-700">
              {content.drivers.map((driverText, i) => (
                <li key={i} className="list-disc">
                  {driverText}
                </li>
              ))}
            </ul>
          )}
          <p className="mt-2.5 text-sm font-medium text-emerald-800">{content.sourceNote}</p>
        </div>

        <p className="text-sm leading-relaxed text-slate-600">{content.gapSummary}</p>

        {content.riskSummary && (
          <p className="border-l-2 border-indigo-400 pl-3.5 text-sm font-medium text-slate-700">
            {content.riskSummary}
          </p>
        )}

        <p className="pt-1 text-sm font-medium text-rose-700">{content.disclaimer}</p>
      </div>
    </section>
  )
}
