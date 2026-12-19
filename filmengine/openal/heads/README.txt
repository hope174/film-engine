Heads that films can be heard through. Each is a set of real measurements of what a head and ears do to sound.

They come from the SADIE II Database, Copyright 2018 The University of York, licensed under the Apache License,
Version 2.0 (see LICENSE-SADIE.txt): https://www.york.ac.uk/sadie-project/database.html
The SOFA files were downloaded from https://sofacoustics.org/data/database/sadie/

    studio    D1, a Neumann KU100 dummy head
    small     H13, a person
    large     H6, a person
    sharp     H16, a person

They were changed from the originals: converted to OpenAL Soft's format with its makemhr program, resampled to
44,100 Hz, and made the same on both sides from the left ear, so the middle stays in the middle. The people's
measurements also use smooth timing for a round head of the size that fits each one best:
    makemhr -r 44100 -m -i D1_48K_24bit_256tap_FIR_SOFA.sofa -o studio.mhr
    makemhr -r 44100 -m -d sphere -c 0.075 -i H13_48K_24bit_256tap_FIR_SOFA.sofa -o small.mhr
    makemhr -r 44100 -m -d sphere -c 0.112 -i H6_48K_24bit_256tap_FIR_SOFA.sofa -o large.mhr
    makemhr -r 44100 -m -d sphere -c 0.102 -i H16_48K_24bit_256tap_FIR_SOFA.sofa -o sharp.mhr
