DELETE FROM public.contextualized_termcode;
DELETE FROM public.ui_profile;
DELETE FROM public.context;
DELETE FROM public.termcode;

ALTER SEQUENCE public.ui_profile_id_seq RESTART WITH 1;
ALTER SEQUENCE public.context_id_seq RESTART WITH 1;
ALTER SEQUENCE public.termcode_id_seq RESTART WITH 1;
