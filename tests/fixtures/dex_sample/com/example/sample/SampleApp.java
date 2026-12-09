package com.example.sample;

import okhttp3.FakeClient;

public class SampleApp extends BaseService implements Greeter {
    public static class Helper {
        public int compute(int x) {
            return x + 1;
        }
    }

    @Override
    public String greet(String name) {
        return prefix() + " " + name;
    }

    @Override
    protected String prefix() {
        return super.prefix() + "!";
    }

    @Override
    public void execute() {
        Helper helper = new Helper();
        int a = helper.compute(switchBranch(2));
        int[] nums = new int[]{10, 20, 30, 40, 50, 60};
        String[] tags = new String[]{"a", "b"};
        String[] copy = tags.clone();

        Greeter anon = new Greeter() {
            @Override
            public String greet(String name) {
                return name + copy.length;
            }
        };
        anon.greet("world");

        Runnable task = () -> helper.compute(nums[0] + a);
        task.run();

        new FakeClient().fetch("https://example.com");
    }

    public static int switchBranch(int code) {
        switch (code) {
            case 1:
                return 10;
            case 2:
                return 20;
            case 3:
                return 30;
            case 1000:
                return 40;
            default:
                return 0;
        }
    }
}
