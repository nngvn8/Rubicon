# General aspects
- read files from /proc/\<pid>/ to obtain process and memory information (what information does this folder contain and how is it structured?)
    - **Added:** `/proc` is virtual: Linux generates its contents when read.
    - **Added:** Per PID: `stat` (identity/state), `status` (summary), `maps` (mappings), `smaps_rollup` (memory totals), `task/` (threads).
    - RSS = Resident Set Size: resident RAM pages, including heap, stack, and mappings.
    - Vm means virtual memory. `VmRSS` reports resident RAM; `VmSize` reports virtual address-space size.
## Window
- Structure
    - plan_id
    - start_time_ns
    - end_time_ns
    - memory: memory integral, dict
        - duration_seconds
        - integral_mib_seconds
        - average_rss_mib
        - sampling_limited: true if fewer than 2 samples fall inside the window)
    - success (`plan` only)
    - query: underlying query (`plan` only)
    - round: current round (`plan` only)
    - warmup: bool encoding "is warmup" (`plan` only)
- Usage
    - Encode time interval
    - Base for memory integral
- Remarks
    - Windows may overlap
    - Gets integral none if one of
        - window not bracketed by samples
        - plan never got a response

# Architecture
- Two main components: Session and Collector
    - Memory session as orchestrator
        - Starts the collector
        - holds configuration such as PID
            - process representation of this process?
                - **Added:** `self.pid` = CU PID; `self.process` = collector process object. Session lives inside the runner.
    - Collector separate **process** (processes can consist of threads), with its own PID. See [spawn](#spawn-process-not-thread).
        - doing the actual measurements
        - Maintains a Pipe, to "carry" collector → session messages, not RSS samples. See [pipe](#pipe-compared-with-a-cli-pipe).
    - collector is stopped using a stopped event. Session runs `finish()`; neither stops the CU.

# Functions 
## MemorySession
- __init__
    - **Added:** Creates the pipe, shared event, and collector process object; does not start sampling.
    
- start
    - "spawns" collector: Starts a new Python interpreter/process running `collect_samples(...)`; not a new thread. See [spawn](#spawn-process-not-thread).
    -  waits until `self.pipe.poll(30)`: `poll(30)` waits at most 30 seconds for data/EOF; `recv()` receives the message.
    - If not ready document errors in metadata otherwise document mesage of pipe in metadata
- check()
    - Read pipe to get messages from collector-child. `poll()` without a timeout checks immediately; it does not wait for future messages.
    - Document errors in metadata and raise RuntimeError on error or unexpected process exit
    - Used by
- baseline()
    - collect samples within timeframe: Child samples continuously; this method waits, then loads that CSV interval. Baseline is measured once, after warmup.
    - compute median of that timeframe and use as basline
    - save in metadata
- begin_plan()
    - reference it in dict via plan id
- complete_plan()
    - enrich window (.update())(window created by begin_plan())
        - endtime
        - success: boolean if successfull, based on terminal string
    - calls check() (to wait for any messages of collector or what for?)
        - **Added:** Checks already-available collector messages/errors after processing a response. Does not wait for a sample.
- finish()
    - end collection
    - set finalize attribute of session to true
        - **Added:** `finalized` prevents repeated finalization; it is set before cleanup, not proof that cleanup succeeded.
    - record benchmark errors, create one for keyboard interrupt
    - trigger stop event
    - close the collector (don't really understand what is happening and being checked there)
        - **Added:** Request stop → wait up to 5 seconds → terminate if still alive → wait again → collect errors/statistics.
        - **Added:** `join()` waits; it does not stop a process. See [stop event](#stop-event-and-shutdown).
    - save some metadata about the sampling (number of samples, max/min/mean of sampling intervals) (not sure what difference between read_ns and interval_ns is)
        - **Added:** Sample interval = distance between sample midpoints, including waits. Code records means/maxima, not minima.
    - integrate over each window and each operator (what's the difference even? Only corrected time? Maybe operator intervall vs timeframe)
        - incomplete plans (not fully written to disk?) are not being integrated (becuase of comparability? Integrability is not a problem)
            - **Added:** No terminal response means no end timestamp. A partial area is calculable, but is not the full-plan integral.

## Helper functions
- process_identity()
    - returns the identity of a function, by returning it's starting time
        - **Added:** Correction: identity of a **process**, using its start time.
        - I think time is being used, because PIDs can be reused apparently? (explain)
            - **Added:** Linux can reuse an exited process's PID. Same PID + different start time identifies replacement.
    - reads the \<pid>stat file to obtain this information
        - **Added:** Path: `/proc/<pid>/stat`; field 22 stores process start time since boot, in clock ticks.
- read_rss()
    - read rss based on source
        - source "status" -> reads status file (key is VmRSS)
- collect_samples()
    - One more read_rss() to raise error if failing
    - Initialize: 
        - set `cpu_start_time` (`time.process_time()`), and `wall_time` (`time.perf_time()`)
            - **Added:** Actual wall timer: `time.perf_counter()`. Differences later measure collector CPU consumption versus elapsed time, including waits.
        - Initialize csv writer, including setting column names (`timestamp_ns`, `rss_bytes`)
    - While loop:
        - perform until stop event is set (set by (only?) `.finish()`) - is checked before update of deadline, but after write subsequent readiness check
            - **Added:** Yes, normally only `finish()`. Errors/signals may end the child independently. See [shutdown](#stop-event-and-shutdown).
        - ProcessLookupError if pid has changed after read of rss (using process_identity)
            - **Added:** Numeric PID may be unchanged: its stored start time is what gets compared.
        - read time is measured with wall time (`time.perf_counter_ns()`)
        - write row and increase counter for written rows
            - row writing
                - timestamp is `floor((start+end)/2)`
                - rss
        - if not ready send ready over pipe (??????)
            - **Added:** First sample is written: tell `MemorySession.start()` it can return. Sampling continues. See [pipe](#pipe-compared-with-a-cli-pipe).
        - approach deadline by adding interval to it
        - wait until end of deadline before proceeding. If deadline has already passed before reaching waiting point, start waiting form now + interval
    - After exit send stopped over pipe including
        - **Added:** On normal loop exit. An exception instead sends an `error` message. CPU/wall figures are elapsed differences.
        - wall time
        - cpu time
        - sample count (= written row count; as each row represents on sample)
- load_samples()
    - create a list of rows, where each row is represented by dict, mapping column name to the value of the column in that row
        - **Added:** Correct; values become integers. Rows failing conversion are skipped, including a potentially unfinished final row.
- integrate()
    - not sure how we use bisect to find high and low of function as bisect does find zeros
        - **Added:** `bisect` finds insertion positions in sorted timestamps, not function zeros. See [example](#bisect-and-window-boundaries).
        - **Added:** You seem to understand its selection role in your next note: "selecting an interval".
    - determined high and low has to be an index of samples (len() also fine for some reason) I think this is selecting an interval?
        - **Added:** Yes. `len(samples)` is a valid insertion position, but not a sample index; this code rejects it before indexing.
    - Count samples within interval, by summing booleans (True=1, False=0)
    - Sampling is deemed limited if there are less than two samples within the lo:hi interval
        - **Added:** Counts requested `[start, end]`, excluding outside neighbors. Limited sampling flags an estimate; it does not automatically reject it.
    - Crop integral interval to the exactly the interval, we want to compute (bracketing samples may lie outside)
    - Sum of trapezoids along the curve
        - Is always cropped to window: interpolate vertices of trapecoid using slope compute slope (f(b)-f(a))/(b-a)
            - Cropping can cause ta or tb to be outside [start, end] then interpolate rss[start] or rss[end] by using slope
                - **Added:** Yes, with one adjustment: the selected neighbors already lie outside; cropping restricts the area to the window.

> [!NOTE]
> **Added explanations: this entire quoted block is new.**
>
> # Pipe compared with a CLI pipe
> - CLI: `producer | consumer` connects producer stdout to consumer stdin.
> - Here: `collect_samples.pipe.send(dict)` → pipe → `MemorySession.pipe.recv()`.
> - Same message-channel idea; no stdin/stdout redirection here. Python serializes/reconstructs dictionaries.
> - `Pipe(duplex=False)` creates two ends in `__init__`: parent receives; child sends.
> - Parent passes the sending end to the child, then closes its own copy. Child's copy remains usable.
>    - **Me**: In the code it sounds as if it must close it's own copy in order for the child pipe to work properly: # The parent must close its copy so child exit becomes EOF on the read end.
>      - **Follow-up:** Sending works even while that parent copy is open. Closing it makes **child exit detectable**: otherwise the parent itself still holds a sending end, preventing EOF.
>    - **Me**: Why do we even save a copy of the child's pipe? (`self._child_pipe = child`). We already have it with self.pipe, don't we? And then we only close this copy for some reason? And we're even closing it on start and on finish?
>      - **Follow-up:** These are **different endpoints**: `self.pipe` receives; `child` sends. `self._child_pipe = child` saves another reference to the sending endpoint, not a newly created endpoint.
>      - **Follow-up:** `.start()` gives the child access to the sending endpoint. Only afterwards can the parent close its own handle; closing before startup would prevent passing a usable endpoint.
>      - **Follow-up:** The close in `finish()` also handles cleanup if startup never completed. Closing an already-closed connection is harmless; it does not close the child's separate handle.
> - `poll(timeout)` checks/waits for readability; `recv()` consumes a message. EOF means all sending ends closed.
    - **Me**: Explain EOF. I know that it translates to End Of File and somehow signal the end of a file or a input. How does it so? is it this literal string? Is it a keyword? When is it (usually or automatically) used.
        - **Follow-up:** EOF is a **condition**, not the literal string `EOF` or a special byte. Reading a regular file reaches EOF when no bytes remain at its current end.
        - **Follow-up:** For a pipe: after **all sending handles close** and buffered data is consumed, reads report EOF. An empty pipe with a sender still open instead waits for more data.
        - **Follow-up:** Python's `Connection.recv()` reports this with `EOFError`; `check()` catches it. `poll()` can report readability for EOF too, since receiving can finish immediately.
> - Messages: `ready` (first sample exists), `error` (collection failed), `stopped` (final statistics).
>    - **Me**: `check()` is th usual way to read from the pipe: Writes for all cases to metadata
> - Samples go directly to CSV; the pipe does not carry them.
> - **Me**: So we're only using the pipe to act based on the different kinds of message types and for error and ready add information to our metadata
> 
> # Spawn: process, not thread
> - `get_context('spawn')` selects how multiprocessing starts children.
> - Creating `Process(target=collect_samples, ...)` prepares an object; `.start()` launches a fresh Python process running `collect_samples(...)`.
> - Runner, collector, and CU have distinct PIDs. CU workers remain threads inside the CU.
> - Session dictionaries stay in the runner; the child receives arguments and explicitly shared communication handles.
> 
> # Stop event and shutdown
> - Separate from the one-way pipe: session → collector through a shared event flag.
> - `.set()` requests stopping; `.is_set()` checks the flag; `.wait(timeout)` wakes on the flag or timeout.
> - A sleeping collector wakes, performs its next sample, sees the flag, then exits normally.
> - `.join(timeout=5)` waits for exit. If still alive, `.terminate()` requests forced termination, followed by another `.join()`.
> - Closing a pipe end releases communication resources; it does not kill a process.
> 
> # Clock offset and uncertainty
> - RSS timestamps and runner times use `CLOCK_MONOTONIC`; native operators use `high_resolution_clock`.
> 
> # Bisect and window boundaries
> - Example: timestamps `[0, 20, 40, 60]` ms; requested window `[25, 45]` ms.
> - `bisect_right(times, 25) - 1` → `lo = 1`, the sample at 20 ms.
> - `bisect_left(times, 45)` → `hi = 3`, the sample at 60 ms.
>   - **Follow-up:** We need `lo` = last sample **≤ start**, hence `bisect_right(start) - 1`; `hi` = first sample **≥ end**, hence `bisect_left(end)`. These bracket an inclusive window.
>   - **Follow-up:** With exact boundaries `[20, 40]`, this picks indices `[1, 2]`. Swapping left/right would unnecessarily pick the outside samples at 0 and 60 ms. For `[25, 45]`, swapping makes no difference because neither boundary exists in the list.
> - `samples[lo:hi+1]` includes 20, 40, 60 ms, providing neighbors around both boundaries.
> - Interpolate at 25 and 45 ms; integrate only 25 → 45, not 20 → 60.
> - Missing neighbors mean no extrapolation: return null integral.
> 
> # Reference links
> - [Python multiprocessing: processes, pipes, events](https://docs.python.org/3.12/library/multiprocessing.html)
> - [Python bisect: sorted-list insertion positions](https://docs.python.org/3.12/library/bisect.html)
> - [Linux /proc layout and memory fields](https://docs.kernel.org/filesystems/proc.html)
> - [Linux process stat fields](https://man7.org/linux/man-pages/man5/proc_pid_stat.5.html)
