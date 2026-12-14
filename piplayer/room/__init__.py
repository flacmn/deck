"""Room tuning: the player plays sweeps, the phone records them at the listening seat, and the player works out a few
cuts for the room's bass peaks and applies them with CamillaDSP. The plan is spcmn/plans/room-tuning.md in the repo.

    measure.py   the sweep, deconvolution, smoothing, averaging, the noise check
    fit.py       the cut-only fit (peaking biquads)
    camilla.py   the CamillaDSP config writer
    sim.py       a simulated room, for working without a speaker or a phone
    wav.py       WAV in and out
    service.py   the network service the phone talks to
"""
