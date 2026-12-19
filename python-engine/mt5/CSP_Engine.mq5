//+------------------------------------------------------------------+
//| CSP_Engine.mq5 — CryptoSignal Pro rule-set ported to MT5 forex    |
//| Strategies: EMA Bear Pullback SHORT, EMA Bull Pullback LONG,      |
//|             Peak Reversal exhaustion SHORT                         |
//| Risk model: ATR SL (1.5x), TP 2.3R, breakeven+step trail from 0.8R |
//| Session gate + candle-close SL discipline + one position at a time |
//+------------------------------------------------------------------+
#property copyright "CryptoSignal Pro"
#property version   "1.00"
#include <Trade\Trade.mqh>

CTrade trade;

// ── Strategy switches ────────────────────────────────────────────
input bool   EnableBearPullback = true;   // EMA Bear Pullback SHORT
input bool   EnableBullPullback = true;   // EMA Bull Pullback LONG
input bool   EnablePeakReversal  = true;   // Peak Reversal exhaustion SHORT
input bool   EnableSessionGate  = true;   // Only trade inside session hours

// ── Entry gates (engine-tuned) ────────────────────────────────────
input double RSI_Low            = 40.0;   // RSI entry low (bear side)
input double RSI_High           = 52.0;   // RSI entry high (both sides)
input double BullRSI_Low        = 38.0;   // Bull side RSI low
input double BullRSI_High       = 58.0;   // Bull side RSI high
input double ADX_Min            = 18.0;   // Min ADX (trending)
input double ADX_Max_Peak       = 30.0;   // Max ADX for Peak Reversal
input double EMA20SlopePct      = 0.30;   // EMA20 slope % over 5 bars
input double EMA21TouchPct      = 0.012; // Touch tolerance EMA21 (fraction)
input double EMA50TouchPct      = 0.020; // Touch tolerance EMA50
input double PeakDropPct        = 12.0;   // Min drop from 10-bar high %
input double PeakHotRSI         = 62.0;   // Max RSI within 10 bars must reach

// ── Risk model ───────────────────────────────────────────────────
input double ATR_SL_Mult        = 1.5;    // SL = ATR × mult
input double RR_Target          = 2.3;    // TP = SL distance × RR
input double TrailActivateR     = 0.8;    // Breakeven lock at +R
input double TrailStepR         = 0.5;    // Lock more every +0.5R
input double FixedLots           = 0.10;  // Lot size when risk% = 0
input double RiskPercent         = 1.0;   // Position risk % of equity (0 = fixed lots)

// ── Session gate (SERVER time hours — see .set notes) ─────────────
input int    SessionOpenHour    = 6;      // Session open (broker/server hour)
input int    SessionCloseHour   = 17;     // Session close (broker/server hour)

// ── Housekeeping ─────────────────────────────────────────────────
input long   Magic              = 20261218;
input int    NewBarCooldown     = 3;      // Bars between entries after a close

int hEMA7,hEMA20,hEMA21,hEMA50,hEMA200,hRSI,hATR,hADX,hMACD;
datetime lastBar=0;

int OnInit()
{
   trade.SetExpertMagicNumber(Magic);
   hEMA7  =iMA(_Symbol,PERIOD_CURRENT,7 ,0,MODE_EMA,PRICE_CLOSE);
   hEMA20 =iMA(_Symbol,PERIOD_CURRENT,20,0,MODE_EMA,PRICE_CLOSE);
   hEMA21 =iMA(_Symbol,PERIOD_CURRENT,21,0,MODE_EMA,PRICE_CLOSE);
   hEMA50 =iMA(_Symbol,PERIOD_CURRENT,50,0,MODE_EMA,PRICE_CLOSE);
   hEMA200=iMA(_Symbol,PERIOD_CURRENT,200,0,MODE_EMA,PRICE_CLOSE);
   hRSI =iRSI(_Symbol,PERIOD_CURRENT,14,PRICE_CLOSE);
   hATR =iATR(_Symbol,PERIOD_CURRENT,14);
   hADX =iADX(_Symbol,PERIOD_CURRENT,14);
   hMACD=iMACD(_Symbol,PERIOD_CURRENT,12,26,9,PRICE_CLOSE);
   if(hEMA7==INVALID_HANDLE||hEMA20==INVALID_HANDLE||hEMA21==INVALID_HANDLE||
      hEMA50==INVALID_HANDLE||hEMA200==INVALID_HANDLE||hRSI==INVALID_HANDLE||
      hATR==INVALID_HANDLE||hADX==INVALID_HANDLE||hMACD==INVALID_HANDLE)
      return INIT_FAILED;
   return INIT_SUCCEEDED;
}
void OnDeinit(const int reason){}

bool Buf(int handle,int bufIdx,int shift,double &val)
{
   double tmp[1];
   if(CopyBuffer(handle,bufIdx,shift,1,tmp)!=1) return false;
   val=tmp[0]; return true;
}

bool SessionOK()
{
   if(!EnableSessionGate) return true;
   MqlDateTime t; TimeCurrent(t);
   return (t.hour>=SessionOpenHour && t.hour<SessionCloseHour);
}

bool HasOpenPosition()
{
   for(int i=PositionsTotal()-1;i>=0;i--)
   {
      if(PositionGetSymbol(i)==_Symbol &&
         PositionGetInteger(POSITION_MAGIC)==Magic) return true;
   }
   return false;
}

double LotsFor(double slDistance)
{
   if(RiskPercent<=0) return FixedLots;
   double tickVal=SymbolInfoDouble(_Symbol,SYMBOL_TRADE_TICK_VALUE);
   double tickSz =SymbolInfoDouble(_Symbol,SYMBOL_TRADE_TICK_SIZE);
   double point  =SymbolInfoDouble(_Symbol,SYMBOL_POINT);
   double slPts  = slDistance/point;
   double riskMoney = AccountInfoDouble(ACCOUNT_EQUITY)*RiskPercent/100.0;
   double lossPerLot= slPts*(tickSz/point)*tickVal;
   double lots= lossPerLot>0 ? riskMoney/lossPerLot : FixedLots;
   double step=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_STEP);
   double minL=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_MIN);
   double maxL=SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_MAX);
   lots=MathFloor(lots/step)*step;
   return MathMin(MathMax(lots,minL),maxL);
}

void Execute(int dir,double atr,double closePrice)
{
   double slDist=atr*ATR_SL_Mult;
   double sl,tp;
   if(dir>0){ sl=closePrice-slDist; tp=closePrice+slDist*RR_Target; }
   else     { sl=closePrice+slDist; tp=closePrice-slDist*RR_Target; }
   sl=NormalizeDouble(sl,_Digits);
   tp=NormalizeDouble(tp,_Digits);
   double lots=LotsFor(slDist);
   bool ok = dir>0
      ? trade.Buy (lots,_Symbol,0,sl,tp,"CSP LONG")
      : trade.Sell(lots,_Symbol,0,sl,tp,"CSP SHORT");
   if(ok) PrintFormat("CSP %s opened lots=%.2f sl=%s tp=%s",
        dir>0?"LONG":"SHORT",lots,DoubleToString(sl,_Digits),DoubleToString(tp,_Digits));
   else   PrintFormat("CSP order failed: %d / %s",trade.ResultRetcode(),trade.ResultRetcodeDescription());
}

// Candle-close discipline trail: lock breakeven at +0.8R, then every +0.5R step
void ManageTrail()
{
   for(int i=PositionsTotal()-1;i>=0;i--)
   {
      ulong ticket=PositionGetTicket(i);
      if(ticket==0) continue;
      if(PositionGetString(POSITION_SYMBOL)!=_Symbol) continue;
      if(PositionGetInteger(POSITION_MAGIC)!=Magic)   continue;
      long type=PositionGetInteger(POSITION_TYPE);
      double open=PositionGetDouble(POSITION_PRICE_OPEN);
      double sl  =PositionGetDouble(POSITION_SL);
      double tp  =PositionGetDouble(POSITION_TP);
      double cur =PositionGetDouble(POSITION_PRICE_CURRENT);
      double step=MathAbs(open-sl); if(step<=0) return;
      double r = (type==POSITION_TYPE_BUY)?(cur-open)/step:(open-cur)/step;
      double lock=-1.0;
      if(r>=3.5) lock=2.5; else if(r>=3.0) lock=2.0; else if(r>=2.5) lock=1.5;
      else if(r>=2.0) lock=1.0; else if(r>=1.5) lock=0.5;
      else if(r>=TrailActivateR) lock=0.0;                    // breakeven
      if(lock<0) return;
      double newSL=(type==POSITION_TYPE_BUY)?open+lock*step:open-lock*step;
      newSL=NormalizeDouble(newSL,_Digits);
      bool improve=(type==POSITION_TYPE_BUY)?(newSL>sl):(sl==0||newSL<sl);
      if(improve) trade.PositionModify(ticket,newSL,tp);
   }
}

void OnTick()
{
   ManageTrail();
   datetime curBar=(datetime)SeriesInfoInteger(_Symbol,PERIOD_CURRENT,SERIES_LASTBAR_DATE);
   if(curBar==lastBar) return;            // process once per closed bar
   lastBar=curBar;

   if(!SessionOK()) return;
   if(HasOpenPosition()) return;

   // All readings from closed bars: shift=1 (signal candle), shift=6 for slope
   double e7,e20,e21,e50,e200,e20p5,rsi,atr,adx,hist;
   double o1,h1,l1,c1;
   if(!Buf(hEMA7 ,0,1,e7)||!Buf(hEMA20,0,1,e20)||!Buf(hEMA21,0,1,e21)||
      !Buf(hEMA50,0,1,e50)||!Buf(hEMA200,0,1,e200)||!Buf(hEMA20,0,6,e20p5)||
      !Buf(hRSI,0,1,rsi)||!Buf(hATR,0,1,atr)||!Buf(hADX,0,1,adx)||
      !Buf(hMACD,2,1,hist)) return;

   MqlRates r1[];
   if(CopyRates(_Symbol,PERIOD_CURRENT,1,1,r1)!=1) return;
   o1=r1[0].open; h1=r1[0].high; l1=r1[0].low; c1=r1[0].close;

   double slope=100.0*(e20-e20p5)/e20p5;
   bool bearStack=(e7<e21 && e21<e50);
   bool bullStack=(e7>e21 && e21>e50);
   bool trendOK  =(adx>=ADX_Min);

   // ── EMA Bear Pullback SHORT ──
   if(EnableBearPullback && bearStack && trendOK &&
      rsi>=RSI_Low && rsi<=RSI_High &&
      slope<=-EMA20SlopePct && slope>=-2.5 &&
      hist<0 && c1<o1)
   {
      bool t21=(h1>=e21*(1.0-EMA21TouchPct) && c1<e21);
      bool t50=(h1>=e50*(1.0-EMA50TouchPct) && c1<e50);
      if(t21||t50){ Execute(-1,atr,c1); return; }
   }

   // ── EMA Bull Pullback LONG ──
   if(EnableBullPullback && bullStack && trendOK &&
      rsi>=BullRSI_Low && rsi<=BullRSI_High &&
      slope>=EMA20SlopePct && slope<=2.5 &&
      hist>0 && c1>o1)
   {
      bool d21=(l1<=e21*(1.0+EMA21TouchPct) && c1>e21);
      bool d50=(l1<=e50*(1.0+EMA50TouchPct) && c1>e50);
      if(d21||d50){ Execute(+1,atr,c1); return; }
   }

   // ── Peak Reversal exhaustion SHORT ──
   if(EnablePeakReversal)
   {
      double hh=0.0, hotRSI=0.0;
      double bufHigh[10],bufRSI[10];
      if(CopyHigh(_Symbol,PERIOD_CURRENT,1,10,bufHigh)==10) hh=bufHigh[ArrayMaximum(bufHigh)];
      if(CopyBuffer(hRSI,0,1,10,bufRSI)==10) hotRSI=bufRSI[ArrayMaximum(bufRSI)];
      double drop=100.0*(hh-c1)/hh;
      bool fullBull=(e7>e21 && e21>e50 && e50>e200);
      if(drop>=PeakDropPct && hotRSI>=PeakHotRSI &&
         rsi<=RSI_High && rsi>=35.0 &&
         !fullBull && c1<o1 && adx<ADX_Max_Peak)
      { Execute(-1,atr,c1); return; }
   }
}
//+------------------------------------------------------------------+
