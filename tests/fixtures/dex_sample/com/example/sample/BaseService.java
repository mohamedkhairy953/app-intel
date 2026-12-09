package com.example.sample;

public abstract class BaseService {
    protected String prefix() {
        return "hi";
    }

    public abstract void execute();
}
