# When an incident opens

The portal opens it by itself and names the release shortly before the trouble. Start there.

1. **Open the incident** and press *Take it on*, so others know that someone is on it.
2. **Did a release cause it?** Open *The release shortly before it* and press *Roll back*. That is nearly always faster than a repair.
3. **If not**, open the service's numbers, click the moment the errors began, then a failed trace, then its log line.
4. **Repair or go back**, wait until the incident reports the recovery, and close it. A serious one needs its report first. A draft is already there.

| Alert | What it means | First look |
|---|---|---|
| Error budget, fast | At this speed the budget for 30 days is gone in two days | Roll back first, search later |
| Error budget, medium or slow | Something fails a little, but all the time | The service's errors by address |
| No pod is ready | The service is probably down | Its environment page says why each pod is not ready |

**The budget is used up.** Then only a site reliability engineer can release, with a reason. Use that for repairs, not for new features.

**The portal says "unknown".** It cannot see the cluster or its numbers. That does not mean the service is down. See [what to do when something breaks](recovery.md).
