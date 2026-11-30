#!/usr/bin/env python3
"""Deterministic, offline virtual-bed experiments; imports the production solver.

The simulated plant is independent from the planner's response assumptions.
No network, printer API, or gcode support exists here.
"""
import argparse
from dataclasses import asdict, dataclass
import json
from math import exp, sin, pi
from pathlib import Path
import random
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT))
from features.bed_screw_adjust.solver import Profile, Response, Screw, Session, Surface, span


@dataclass
class Case:
    name: str
    shape: str
    plant: str = 'rigid'
    validated: bool = True
    turn_scale: float = 1.0
    measurement_noise: float = 0.001
    unstable: bool = False
    drift: float = 0
    artifact: str = ''
    allow_trials: bool = False
    variable_turns: bool = False


CASES = [Case(**case) for case in json.loads((Path(__file__).parent/'data/scenarios.json').read_text())['cases']]
BASELINES = {item['name']:item['z'] for item in json.loads((Path(__file__).parent/'data/baseline-meshes.json').read_text())['surfaces']}


def geometry(size=350, count=9):
    xy=tuple((size*x/(count-1),size*y/(count-1)) for y in range(count) for x in range(count))
    profile=Profile((Screw('front-left',size*.13,size*.09,.7),
                     Screw('front-right',size*.87,size*.09,.7),
                     Screw('rear-right',size*.87,size*.90,.7),
                     Screw('rear-left',size*.13,size*.90,.7)))
    return xy,profile


def shape_z(shape,x,y):
    tilt=.17*x-.11*y
    bowl=.14*(x*x+y*y)
    peak=lambda a,b:.24*exp(-((x-a)**2+(y-b)**2)/.012)
    shapes={
        'flat':0, 'tiny':.003*x-.002*y, 'tilt_x':.22*x, 'tilt':tilt,
        'bowl':bowl, 'tilted_bowl':bowl+tilt, 'dome':-bowl,
        'trough':.20*x*x, 'tilted_trough':.20*x*x+tilt,
        'saddle':.20*x*y, 'corner':.15*(x+1)*(y+1),
        'peak':peak(1,1), 'tilted_peak':tilt+peak(1,1),
        'four_peaks':sum(peak(a,b) for a in (-1,1) for b in (-1,1)),
        'bump':.25*exp(-((x-.25)**2+(y+.25)**2)/.018),
        'lip':.16*exp(-((x-1)/.06)**2),
        'ripples':.035*sin(4*pi*x)+.025*sin(3*pi*y),
        'rows':.06*(1 if round((y+1)*4)%2 else -1),
    }
    return shapes[shape]


def bilinear_columns(xy,profile):
    xs=[s.x for s in profile.screws];ys=[s.y for s in profile.screws]
    def weights(x,y):
        u=(x-min(xs))/(max(xs)-min(xs));v=(y-min(ys))/(max(ys)-min(ys))
        return ((1-u)*(1-v),u*(1-v),u*v,(1-u)*v)
    return tuple(tuple(weights(x,y)[j]*s.clockwise_mm_per_turn for x,y in xy)
                 for j,s in enumerate(profile.screws))


def run_case(case,seed=7,size=350,count=9):
    rng=random.Random(seed)
    xy,profile=geometry(size,count)
    normalized=[(2*x/size-1,2*y/size-1) for x,y in xy]
    truth=list(BASELINES[case.name]) if size==350 and count==9 and case.name in BASELINES else [shape_z(case.shape,x,y) for x,y in normalized]
    initial_truth=list(truth)
    sigma=max(.003,case.measurement_noise*3)
    def measured(artifact=None,confirmed=frozenset(),approach_checked=False):
        artifact=case.artifact if artifact is None else artifact
        z=[v+rng.uniform(-case.measurement_noise,case.measurement_noise) for v in truth]
        if artifact == 'edge':
            z[-1]+=.35
        if artifact == 'smooth_bias':
            z=[v+.17*x-.11*y for v,(x,y) in zip(z,normalized)]
        if artifact == 'direction':
            z=[v+.06*(1 if (i//count)%2 else -1) for i,v in enumerate(z)]
        return Surface(xy,tuple(z),sigma,not case.unstable,confirmed,approach_checked)
    baseline=measured(case.artifact)
    rigid=Response.rigid_prior(baseline,profile)
    plant=bilinear_columns(xy,profile) if case.plant=='bilinear' else rigid.columns
    # Intentionally wrong rigid planner in flex/wrong-knob experiments.
    model=Response(plant,(True,)*4,0.01,'synthetic validated shape') if case.validated else rigid
    session=Session(baseline,profile,model)
    decision=session.suggest()
    trace=[];physical_turns=[0.0]*4;confirmed=frozenset();final_verified=False;approach_checked=False
    for step in range(40):
        record=asdict(decision)
        record.pop('expected_delta_mm',None)
        record['actual_range_mm']=span(truth)
        record['planner_range_mm']=span(session.surface.z)
        trace.append(record)
        if decision.kind == 'ready':
            decision=session.suggest()
            continue
        if decision.kind == 'complete' and decision.trial_available and case.allow_trials:
            # Explicit simulated USER choice, not autonomous planner exploration.
            decision=session.suggest_trial()
            if decision.kind == 'adjust':
                continue
        if decision.kind in ('complete','stop'):
            final_verified=not session.sparse_since_survey
            break
        if decision.kind=='measure' and decision.reason=='thermal_or_measurement_instability':
            break  # simulated drift cannot be resolved by a turn
        if decision.kind=='measure' and decision.reason=='confirm_scan_approach':
            if case.artifact == 'direction':
                trace.append({'kind':'stop','reason':'sensor_or_approach_disagreement','actual_range_mm':span(truth)})
                break
            session.confirm_approach()
            approach_checked=True
            decision=session.suggest()
            continue
        if decision.kind=='measure' and decision.reason=='confirm_local_features':
            if case.artifact in ('edge','direction'):
                # Adapter discovers sensor/approach disagreement; no correction is issued.
                trace.append({'kind':'stop','reason':'sensor_or_approach_disagreement','actual_range_mm':span(truth)})
                break
            confirmed=confirmed | frozenset(decision.check_indices)
            session.confirm_features(decision.check_indices)
            decision=session.suggest()
            continue
        if decision.kind in ('measure','verify'):
            decision=session.observe_surface(measured(confirmed=confirmed,approach_checked=approach_checked))
            final_verified=True
            continue
        j=next(i for i,s in enumerate(profile.screws) if s.name==decision.screw)
        actual_j=(j+1)%4 if case.plant=='wrong_knob' else j
        amount=decision.turns*(rng.uniform(.6,1.45) if case.variable_turns else case.turn_scale)
        before=list(truth)
        physical_turns[actual_j]+=amount
        for i,(x,y) in enumerate(normalized):
            truth[i]+=plant[actual_j][i]*amount
            if case.plant=='flex':
                truth[i]+=.6*amount*exp(-((x-.4)**2+(y+.3)**2)/.25)
            truth[i]+=case.drift
        # Paired contact observations in a consistent coordinate frame.
        contacts={i:truth[i]-before[i]+rng.uniform(-case.measurement_noise,case.measurement_noise)
                  for i in decision.check_indices}
        record['actual_delta_mm']=[a-b for a,b in zip(truth,before)]
        record['verification_deltas_mm']=contacts
        decision=session.observe(decision.action_id,contacts)
        final_verified=False
    else:
        raise AssertionError(f'Unbounded control loop: {case.name}')
    return {
        'case':asdict(case),'seed':seed,'bed_size_mm':size,'grid_count':count,
        'xy':xy,'initial_z':initial_truth,'initial_measured_z':baseline.z,'final_z':truth,
        'initial_range_mm':span(initial_truth),'final_range_mm':span(truth),
        'suggested_actions':session.actions,'physical_turns':physical_turns,
        'final_full_surface_verified':final_verified,'trace':trace,
        'terminal_reason':trace[-1]['reason'],
        'known_limitation': ('A stable smooth sensor bias is indistinguishable from real tilt '
                             'to this single-surface algorithm. Independent baseline validation '
                             'is required; the physical bed can worsen despite a flatter sensed mesh.'
                             if case.artifact == 'smooth_bias' else ''),
    }


def report(results,out):
    out.mkdir(parents=True,exist_ok=True)
    (out/'results.json').write_text(json.dumps(results,indent=2))
    lines=['# Offline screw-adjustment simulations','',
           'Synthetic surfaces and synthetic mechanics, not printer validation. '
           'All dimensions are millimeters. Planner and plant are separate; '
           'validated response profiles here are synthetic test inputs, not K2 hardware profiles.','',
           '| Case | Initial range | Final range | Turns requested | Stop reason |',
           '|---|---:|---:|---:|---|']
    for r in results:
        lines.append(f"| {r['case']['name']} | {r['initial_range_mm']:.4f} | {r['final_range_mm']:.4f} | {r['suggested_actions']} | {r['terminal_reason']} |")
    lines+=['','The smooth-sensor-bias scenario intentionally violates the trusted-surface '
            'assumption. It demonstrates an unresolved observability limit, not a successful correction. '
            'A flatter sensed mesh can accompany a worse physical bed. Independent probe validation '
            'belongs in the acquisition adapter.','', '`results.json` contains all physical grids, baseline/final surfaces, '
            'requested turns, predicted ranges, observed deltas, and measurement requests.','',
            'Reproduce: `python developer-tools/screw-simulations/run.py --output /tmp/screw-simulations`']
    (out/'REPORT.md').write_text('\n'.join(lines)+'\n')
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
    except ImportError:
        return
    selected=['diagonal_tilt','tilted_bowl','fixed_saddle','adjustable_saddle',
              'tilt_and_corner_peak','four_corner_peaks','unexpected_bed_flex','wrong_knob']
    fig,axes=plt.subplots(len(selected),3,figsize=(11,19),layout='constrained')
    for row,name in enumerate(selected):
        r=next(r for r in results if r['case']['name']==name)
        n=r['grid_count'];vmin=min(r['initial_z']+r['final_z']);vmax=max(r['initial_z']+r['final_z'])
        for col,key in enumerate(('initial_z','final_z')):
            data=[r[key][i*n:(i+1)*n] for i in range(n)]
            im=axes[row,col].imshow(data,origin='lower',extent=(0,r['bed_size_mm'],0,r['bed_size_mm']),vmin=vmin,vmax=vmax,cmap='coolwarm')
            axes[row,col].set_title(f"{name}: {'initial' if col==0 else 'final'}")
            fig.colorbar(im,ax=axes[row,col],fraction=.045,label='Z mm')
        vals=[t['actual_range_mm'] for t in r['trace']]
        axes[row,2].plot(vals,'o-');axes[row,2].set_ylim(bottom=0)
        axes[row,2].set_title(f"{r['suggested_actions']} requested turns; physical range")
        axes[row,2].set_xlabel('Decision / measurement event');axes[row,2].set_ylabel('Range mm')
    fig.savefig(out/'simulation-surfaces.png',dpi=130);plt.close(fig)


def verify_results(results):
    """Fail the offline run on lost termination, chasing or incorrect success."""
    fixed={'flat','bowl','dome','trough','fixed_saddle','corner_peak','four_corner_peaks',
           'local_debris_bump','edge_lip','ripples','noisy_nearly_flat','unstable_baseline',
           'cartographer_edge_artifact','direction_dependent_rows','unknown_bilinear_response'}
    responsive={'tilt_x','diagonal_tilt','tilted_bowl','tilted_trough','adjustable_saddle',
                'broad_high_corner','tilt_and_corner_peak','underturn_60_percent',
                'overturn_145_percent','unknown_response','variable_manual_turns'}
    for result in results:
        name=result['case']['name']
        assert result['suggested_actions']<=12 and len(result['trace'])<40,name
        if name in fixed:assert result['suggested_actions']==0,name
        if name in responsive:assert result['final_range_mm']<result['initial_range_mm']-.1,name
        if name=='undetected_smooth_sensor_bias':
            assert result['known_limitation'] and result['final_range_mm']>.4,name


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=Path('/tmp/screw-simulations'))
    parser.add_argument('--seeds',type=int,default=1)
    args=parser.parse_args()
    results=[run_case(c,seed=7+s) for s in range(args.seeds) for c in CASES]
    verify_results(results)
    report(results,args.output)
    for r in results:
        print(f"{r['case']['name']:32} {r['initial_range_mm']:.4f} -> {r['final_range_mm']:.4f}  {r['suggested_actions']:2} turns  {r['terminal_reason']}")


if __name__ == '__main__':
    main()
