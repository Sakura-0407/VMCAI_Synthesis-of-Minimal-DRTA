# DRTA synthesis with node merging and a bit-vector SMT encoding

This artifact accompanies the journal extension of our VMCAI 2026 paper. It includes the Python synthesis modules used in the journal experiments. The [VMCAI artifact on main](https://github.com/Sakura-0407/VMCAI_Synthesis-of-Minimal-DRTA/tree/main) contains the earlier implementation and the shared benchmarks.

## Run the example

From the repository root, use Python 3.12 and install the dependencies in a virtual environment.

~~~sh
python -m pip install -r journal/requirements.txt
python docker/RTA/journal_synthesis.py docker/benchmarks/automata/4_7_6/4_7_6-5.py
~~~

The input defines two lists, **positive_samples** and **negative_samples**. Each timed word consists of action and delay pairs. Delays are measured from the preceding event, or from the start for the first event. The program replays the input samples on the synthesized DRTA and prints the automaton and the candidate checks as JSON. Set **--timeout-ms** to change the time allowed for each Z3 check. A smaller candidate with an unknown outcome remains unresolved.

## Experimental configurations

Select a row with **--method**. The default is **compatible-graph-lb**. Both graph configurations with a lower bound use a greedy search for a conflict clique of size at most four. This cap applies to the starting bound. The search can return a DRTA with more states.

| Method | 3DRTA construction | Encoding | Search starts at |
| --- | --- | --- | --- |
| original | Exact merging | Earlier Boolean SAT encoding | One state in the benchmark implementation |
| compatible-prefix | Compatible merging | Prefix encoding | One state |
| compatible-graph | Compatible merging | Graph path encoding | One state |
| compatible-graph-lb | Compatible merging | Graph path encoding | Witnessed lower bound |
| dont-care-graph-lb | Don't-care merging | Graph path encoding | Witnessed lower bound |

## Implementation

* [OnTheFly3RTA.py](../docker/RTA/OnTheFly3RTA.py) implements on-the-fly construction with compatible merging and don't-care merging.
* [GraphPathEncoding.py](../docker/RTA/GraphPathEncoding.py) encodes observed paths with Boolean membership and acceptance variables and bit-vector transition targets.
* [GraphLowerBound.py](../docker/RTA/GraphLowerBound.py) finds distinguishing suffixes and a lower bound on the number of states. [GraphSearchConstraints.py](../docker/RTA/GraphSearchConstraints.py) adds witness constraints during encoding.
* [Synthesis.py](../docker/RTA/Synthesis.py) searches over candidate state counts, decodes the model, and completes the transition guards.
* [PrefixEncoding.py](../docker/RTA/PrefixEncoding.py) implements the prefix comparison. [Encoding.py](../docker/RTA/Encoding.py) also provides the earlier quotient encoding used by the baseline.
