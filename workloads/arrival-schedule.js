// k6 v2.4.0: finite schedule via a flat ramping-arrival-rate stage.
// The legacy constant-arrival-rate executor has an unbounded timer loop
// that can emit additional offers while duration cancellation is delayed.
// The flat stage schedules exactly rate*seconds slots, starting at 1/rate.
// A 1us transition to zero adds <1 offer at all admitted rates, and the
// 250ms zero-rate tail leaves time for the last scheduled slot to dispatch.
// The tail is not part of the nominal measurement denominator.
export const ARRIVAL_SCHEDULER = 'finite_flat_v1';
export function finiteArrival(rate, seconds, preAllocatedVUs, maxVUs) {
  if (![10,100,250,500,1000,2500,5000].includes(rate) ||
      !Number.isInteger(seconds) || seconds<10 || seconds>45) {
    throw new Error('invalid finite arrival contract');
  }
  return {executor:'ramping-arrival-rate', startRate:rate, timeUnit:'1s',
    stages:[{duration:seconds+'s',target:rate},{duration:'1us',target:0},
      {duration:'250ms',target:0}],preAllocatedVUs,maxVUs,gracefulStop:'5s'};
}
