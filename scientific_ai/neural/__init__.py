"""The scientific feature-token mixture-of-experts family (NF-1T).

What is here, and what each part may import

* ``config``     -- one member of the family, validated, with a digest;
* ``family``     -- the family's members: the development model, the scale
                    ladder and the flagship;
* ``units``      -- the physical dimension of a unit as this repository
                    spells it (``docs/unit_inventory.json`` is the authority
                    on WHICH unit a quantity has; this only reads it);
* ``tokens``     -- the token layout every part of the family agrees on;
* ``features``   -- the feature and target schemas and the tokenizer that
                    turns a governed scientific record into tokens;
* ``accounting`` -- the exact parameter count of a configuration, by
                    category, and what "active per token" means;
* ``solver``     -- the architecture that meets a parameter budget;
* ``estimates``  -- memory, FLOP and communication ESTIMATES, with their
                    assumptions, never benchmarks;
* ``claims``     -- the claim vocabulary and the model-status ladder;
* ``manifests``  -- the model, dataset, training and checkpoint documents;
* ``documents``  -- the model manifest a configuration and its evidence
                    give;
* ``datasets``   -- governed samples, splits and leakage checks;
* ``source_surface_adsorption`` -- the development dataset's source: runs
                    of the admitted Langmuir-capture model through the
                    governed runner;
* ``constraints`` -- the external scientific constraints a prediction is
                    checked against;
* ``ood``        -- whether an input is one the model has any business
                    answering;
* ``status``     -- the substrate's current status, derived from its
                    committed documents;
* ``model``      -- the JAX implementation: network, meta validation,
                    training, checkpoints, evaluation and parallel plans.

Everything but ``model`` needs nothing beyond the standard library, NumPy
and this repository's ``scientific`` package. ``model`` needs the
``neural`` extra (``uv sync --extra neural``) and refuses with a named
error when it is absent. ``tests/test_neural_boundary.py`` holds this list
to the modules the package holds.
"""
